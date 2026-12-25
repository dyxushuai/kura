"""End-to-end tests for kura local telemetry, stats rollup, redaction, and read-only safety."""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import tempfile
import urllib.request
import unittest
from pathlib import Path

from e2e_helpers import (
    McpStdioClient,
    make_synthetic_pat_secret,
    resolve_kura_bin,
    run_cmd,
    seed_synthetic_wiki,
)


def _spawn_http_server(argv: list[str]) -> tuple[subprocess.Popen[str], str]:
    proc = subprocess.Popen(
        argv,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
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

    def test_cli_mcp_http_telemetry_redaction_and_maintain_fingerprint(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kura-e2e-obs-") as td:
            root = seed_synthetic_wiki(Path(td) / "wiki")

            # Seed one long active memory (>600B promote candidate) and one cold memory.
            long_text = "Durable engineering runbook checklist. " + ("verification " * 50)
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

            # MCP stdio call also records telemetry.
            with McpStdioClient(self.kura_bin, root) as client:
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
