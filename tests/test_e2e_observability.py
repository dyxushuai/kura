"""End-to-end tests for kura local telemetry, stats rollup, redaction, and read-only safety."""

from __future__ import annotations

import concurrent.futures
import json
import os
import re
import signal
import subprocess
import tempfile
import threading
import urllib.request
import unittest
from pathlib import Path

from e2e_helpers import (
    McpHttpClient,
    make_note_md,
    make_synthetic_pat_secret,
    resolve_kura_bin,
    run_cmd,
    seed_synthetic_wiki,
)


def _spawn_http_server(argv: list[str], env: dict[str, str] | None = None) -> tuple[subprocess.Popen[str], str]:
    proc = subprocess.Popen(
        argv,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        env=env,
    )
    assert proc.stderr is not None
    line = proc.stderr.readline()
    m = re.search(r"http://([^:\s]+):(\d+)/mcp", line)
    if not m:
        rest = proc.stderr.read()
        proc.kill()
        raise AssertionError(f"failed to parse bound URL from stderr: {line!r} {rest!r}")
    return proc, f"http://{m.group(1)}:{m.group(2)}"


class TestKuraObservabilityE2E(unittest.TestCase):
    kura_bin: Path

    @classmethod
    def setUpClass(cls) -> None:
        cls.kura_bin = resolve_kura_bin()

    def test_cli_http_mcp_telemetry_redaction_and_maintain_fingerprint(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kura-e2e-obs-") as td:
            root = seed_synthetic_wiki(Path(td) / "wiki")

            # Seed one long active memory (>1500 chars promote candidate) and one cold memory.
            long_text = "Durable engineering runbook checklist. " + ("verification " * 130)
            r_hot = run_cmd([
                str(self.kura_bin), "memory", "save", "--root", str(root),
                "--scope", "global", "--kind", "procedure",
                "--tags", "runbook,verify", "--text", long_text, "--force", "--json",
            ])
            self.assertEqual(r_hot.returncode, 0, r_hot.stderr)
            hot_id = json.loads(r_hot.stdout)["id"]

            r_cold = run_cmd([
                str(self.kura_bin), "memory", "save", "--root", str(root),
                "--scope", "global", "--kind", "fact",
                "--tags", "archive", "--text", "Unused legacy note for cold detection.", "--force", "--json",
            ])
            self.assertEqual(r_cold.returncode, 0, r_cold.stderr)
            cold_id = json.loads(r_cold.stdout)["id"]

            # Trigger similar_exists write friction.
            r_dup = run_cmd([
                str(self.kura_bin), "memory", "save", "--root", str(root),
                "--scope", "global", "--kind", "fact",
                "--text", "Unused legacy note for cold detection!", "--json",
            ])
            self.assertNotEqual(r_dup.returncode, 0)
            self.assertEqual(json.loads(r_dup.stdout)["status"], "similar_exists")

            # Baseline maintain fingerprint before searches.
            r_m1 = run_cmd([str(self.kura_bin), "maintain", "--root", str(root), "--json"])
            self.assertEqual(r_m1.returncode, 0, r_m1.stderr)
            fp1 = json.loads(r_m1.stdout)["fingerprint"]

            # Hit hot memory, miss one query, and send one secret query that must be redacted.
            r_hit = run_cmd([str(self.kura_bin), "memory", "search", "runbook checklist", "--root", str(root), "--json"])
            self.assertEqual(r_hit.returncode, 0, r_hit.stderr)
            self.assertEqual(json.loads(r_hit.stdout)["results"][0]["id"], hot_id)

            r_miss = run_cmd([str(self.kura_bin), "search", "nonexistent xyzzy foobar", "--root", str(root), "--json"])
            self.assertEqual(r_miss.returncode, 0, r_miss.stderr)
            self.assertEqual(json.loads(r_miss.stdout)["results"], [])

            secret = make_synthetic_pat_secret()
            r_sec_q = run_cmd([str(self.kura_bin), "search", f"token {secret}", "--root", str(root), "--json"])
            self.assertEqual(r_sec_q.returncode, 0, r_sec_q.stderr)

            # Streamable HTTP MCP call also records telemetry.
            with McpHttpClient(self.kura_bin, root) as client:
                client.request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}})
                client.notify("notifications/initialized")
                _, _, rc_err = client.call_tool("kura_recall", {"query": "runbook checklist", "budget_bytes": 120})
                self.assertFalse(rc_err)

            # Secret must never appear in telemetry jsonl.
            tel_raw = (root / ".cache" / "kura-telemetry.jsonl").read_text(encoding="utf-8")
            self.assertNotIn(secret, tel_raw)
            self.assertIn("[redacted]", tel_raw)

            # CLI stats rollup.
            r_st = run_cmd([str(self.kura_bin), "stats", "--root", str(root), "--days", "7", "--json"])
            self.assertEqual(r_st.returncode, 0, r_st.stderr)
            st = json.loads(r_st.stdout)
            self.assertGreaterEqual(st["total_events"], 6)
            self.assertGreaterEqual(st["zero_hit_calls"], 2)
            self.assertEqual(st["write_similar"], 1)
            self.assertIn(hot_id, {h["id"] for h in st["hot_memories"]})
            self.assertTrue(any(h["id"] == hot_id and h["promote_candidate"] for h in st["hot_memories"]))
            self.assertIn(cold_id, st["cold_memories"])

            # Maintain includes telemetry_7d without altering deterministic content fingerprint.
            r_m2 = run_cmd([str(self.kura_bin), "maintain", "--root", str(root), "--json"])
            self.assertEqual(r_m2.returncode, 0, r_m2.stderr)
            m2 = json.loads(r_m2.stdout)
            self.assertEqual(m2["fingerprint"], fp1)
            self.assertGreaterEqual(m2["telemetry_7d"]["total_events"], 6)

            # HTTP GET /api/stats parity.
            proc, base = _spawn_http_server([str(self.kura_bin), "serve", "--root", str(root), "--host", "127.0.0.1", "--port", "0"])
            try:
                with urllib.request.urlopen(f"{base}/api/stats?days=7", timeout=10.0) as resp:
                    self.assertEqual(resp.status, 200)
                    st_http = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(st_http["total_events"], st["total_events"])
            finally:
                proc.send_signal(signal.SIGTERM)
                proc.wait(timeout=5.0)

    def test_readonly_dir_telemetry_is_silent_noop(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kura-e2e-obs-ro-") as td:
            root = seed_synthetic_wiki(Path(td) / "wiki")
            # Pre-build index then lock down .cache read-only (best-effort skip when running as root).
            if os.geteuid() == 0:
                return
            r_sync = run_cmd([str(self.kura_bin), "sync-index", "--root", str(root)])
            self.assertEqual(r_sync.returncode, 0, r_sync.stderr)
            cache_dir = root / ".cache"
            cache_dir.chmod(0o555)
            try:
                r_q = run_cmd([str(self.kura_bin), "search", "alpha", "--root", str(root), "--no-cache", "--json"])
                self.assertEqual(r_q.returncode, 0, r_q.stderr)
                self.assertGreaterEqual(len(json.loads(r_q.stdout)["results"]), 1)
            finally:
                cache_dir.chmod(0o755)

    def _post_json(self, url: str, payload: dict[str, object]) -> int:
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json", "Accept": "application/json, text/event-stream"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=10.0) as resp:
            resp.read()
            return int(resp.status)

    def test_telemetry_opt_out_env_and_flag(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kura-e2e-notel-") as td:
            base = Path(td)
            root_env = seed_synthetic_wiki(base / "wiki_env")
            note_fp = base / "note.md"
            note_fp.write_text(make_note_md("notel-note", "NoTel Note", "Body.\n"), encoding="utf-8")
            env_off = {**os.environ, "KURA_NO_TELEMETRY": "1"}

            for argv in (
                [str(self.kura_bin), "search", "alpha", "--root", str(root_env), "--json"],
                [str(self.kura_bin), "write", "notes/notel-note.md", "--file", str(note_fp), "--root", str(root_env)],
                [str(self.kura_bin), "memory", "save", "--root", str(root_env), "--scope", "global", "--kind", "fact", "--text", "opt out env memory fact", "--json"],
                [str(self.kura_bin), "memory", "search", "opt out env", "--root", str(root_env), "--json"],
                [str(self.kura_bin), "recall", "alpha", "--root", str(root_env), "--json"],
            ):
                res = run_cmd(argv, env=env_off)
                self.assertEqual(res.returncode, 0, res.stdout + res.stderr)

            with McpHttpClient(self.kura_bin, root_env, env=env_off) as client:
                client.request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}})
                client.notify("notifications/initialized")
                self.assertFalse(client.call_tool("wiki_search", {"query": "alpha"})[2])
                self.assertFalse(client.call_tool("kura_recall", {"query": "alpha"})[2])

            proc, base_url = _spawn_http_server(
                [str(self.kura_bin), "serve", "--root", str(root_env), "--host", "127.0.0.1", "--port", "0"],
                env=env_off,
            )
            try:
                with urllib.request.urlopen(f"{base_url}/api/search?q=alpha", timeout=10.0) as r:
                    self.assertEqual(r.status, 200)
                self.assertEqual(self._post_json(f"{base_url}/api/memory/search", {"query": "opt out"}), 200)
                self.assertEqual(self._post_json(f"{base_url}/api/recall", {"query": "alpha"}), 200)
                self.assertEqual(
                    self._post_json(
                        f"{base_url}/mcp",
                        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "wiki_search", "arguments": {"query": "alpha"}, "_meta": {"io.modelcontextprotocol/protocolVersion": "2026-07-28", "io.modelcontextprotocol/clientInfo": {"name": "e2e", "version": "1"}, "io.modelcontextprotocol/clientCapabilities": {}}}},
                    ),
                    200,
                )
            finally:
                proc.send_signal(signal.SIGTERM)
                proc.wait(timeout=5.0)
            self.assertFalse((root_env / ".cache" / "kura-telemetry.jsonl").exists())

            root_flag = seed_synthetic_wiki(base / "wiki_flag")
            for argv in (
                [str(self.kura_bin), "--no-telemetry", "search", "alpha", "--root", str(root_flag), "--json"],
                [str(self.kura_bin), "search", "alpha", "--root", str(root_flag), "--no-telemetry", "--json"],
                [str(self.kura_bin), "write", "notes/notel-note.md", "--file", str(note_fp), "--no-telemetry", "--root", str(root_flag)],
                [str(self.kura_bin), "memory", "save", "--root", str(root_flag), "--scope", "global", "--kind", "fact", "--text", "opt out flag memory fact", "--no-telemetry", "--json"],
                [str(self.kura_bin), "memory", "search", "opt out flag", "--root", str(root_flag), "--no-telemetry", "--json"],
                [str(self.kura_bin), "recall", "alpha", "--root", str(root_flag), "--no-telemetry", "--json"],
            ):
                res = run_cmd(argv)
                self.assertEqual(res.returncode, 0, res.stdout + res.stderr)

            with McpHttpClient(self.kura_bin, root_flag, extra_args=["--no-telemetry"]) as client:
                client.request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}})
                client.notify("notifications/initialized")
                self.assertFalse(client.call_tool("wiki_search", {"query": "alpha"})[2])

            proc2, base_url2 = _spawn_http_server(
                [str(self.kura_bin), "serve", "--root", str(root_flag), "--host", "127.0.0.1", "--port", "0", "--no-telemetry"],
            )
            try:
                with urllib.request.urlopen(f"{base_url2}/api/search?q=alpha", timeout=10.0) as r:
                    self.assertEqual(r.status, 200)
                self.assertEqual(
                    self._post_json(
                        f"{base_url2}/mcp",
                        {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "kura_recall", "arguments": {"query": "alpha"}, "_meta": {"io.modelcontextprotocol/protocolVersion": "2026-07-28", "io.modelcontextprotocol/clientInfo": {"name": "e2e", "version": "1"}, "io.modelcontextprotocol/clientCapabilities": {}}}},
                    ),
                    200,
                )
            finally:
                proc2.send_signal(signal.SIGTERM)
                proc2.wait(timeout=5.0)
            self.assertFalse((root_flag / ".cache" / "kura-telemetry.jsonl").exists())

    def test_locked_telemetry_rotation_under_concurrency(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kura-e2e-rot-") as td:
            root = seed_synthetic_wiki(Path(td) / "wiki")
            self.assertEqual(run_cmd([str(self.kura_bin), "sync-index", "--root", str(root)]).returncode, 0)
            tel_path = root / ".cache" / "kura-telemetry.jsonl"
            prev_path = root / ".cache" / "kura-telemetry.jsonl.1"
            row = json.dumps({
                "ts_ms": 1700000000000, "op": "wiki_search", "transport": "cli",
                "scope": "", "status": "ok", "ok": True, "hits": 1,
                "top_ids": ["alpha-trader"], "top_score": 10.0, "truncated": False,
                "index_mode": "disk", "elapsed_ms": 1.0, "q_len": 5, "q_preview": "alpha",
            }) + "\n"
            repeats = (5_000_000 // len(row.encode("utf-8"))) + 5
            tel_path.write_text(row * repeats, encoding="utf-8")
            self.assertGreaterEqual(tel_path.stat().st_size, 5_000_000)

            barrier = threading.Barrier(4)

            def _run_search(idx: int) -> int:
                barrier.wait(timeout=10.0)
                r = run_cmd([str(self.kura_bin), "search", f"alpha {idx}", "--root", str(root), "--json"])
                return r.returncode

            with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
                codes = list(pool.map(_run_search, range(4)))
            self.assertEqual(codes, [0, 0, 0, 0])
            self.assertTrue((root / ".cache" / "kura-telemetry.lock").exists())
            self.assertTrue(prev_path.is_file())
            self.assertGreaterEqual(prev_path.stat().st_size, 5_000_000)
            self.assertTrue(tel_path.is_file())
            self.assertLess(tel_path.stat().st_size, 100_000)
            new_rows = [json.loads(ln) for ln in tel_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
            self.assertEqual(len(new_rows), 4)
            self.assertTrue(all(r["op"] == "wiki_search" for r in new_rows))
