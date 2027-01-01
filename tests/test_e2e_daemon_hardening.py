"""End-to-end hardening tests for daemon auth fail-closed, backrun SIGTERM, soul budgets, and recall 0."""

from __future__ import annotations

import hashlib
import json
import os
import re
import signal
import stat
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
import unittest
from pathlib import Path

from e2e_helpers import make_note_md, resolve_kura_bin, run_cmd, seed_synthetic_wiki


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


def _http_req(
    url: str,
    *,
    method: str = "GET",
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, str]:
    req = urllib.request.Request(url, data=body, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10.0) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8")


class KuraDaemonHardeningE2ETests(unittest.TestCase):
    def setUp(self) -> None:
        self.bin = resolve_kura_bin()

    def test_auth_rejection_fails_closed_on_every_mutation_family(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kura-auth-fc-") as td:
            base = Path(td)
            root = base / "wiki"
            seed_synthetic_wiki(root)
            tok = "real-daemon-secret-tok"
            saved = run_cmd([str(self.bin), "memory", "save", "--root", str(root), "--text", "Keep me active for auth test.", "--json"])
            self.assertEqual(saved.returncode, 0, saved.stderr)
            mid = json.loads(saved.stdout)["id"]

            draft = base / "draft.md"
            draft.write_text(make_note_md("blocked-note", "Blocked Note", "Must not write locally.\n"), encoding="utf-8")

            proc, base_url = _spawn_http_server([
                str(self.bin), "serve", "--root", str(root), "--host", "127.0.0.1", "--port", "0", "--token", tok,
            ])
            try:
                disc = root / ".cache" / "kura-serve.json"
                for _ in range(40):
                    if disc.exists():
                        break
                    time.sleep(0.05)
                self.assertTrue(disc.exists())

                cases = [
                    ["write", "notes/blocked-note.md", "--file", str(draft), "--root", str(root)],
                    ["inbox", "blocked-drop", "--file", str(draft), "--root", str(root)],
                    ["log", "--root", str(root), "--verb", "query", "--summary", "blocked-log"],
                    ["maintain", "--root", str(root), "--json"],
                    ["memory", "save", "--root", str(root), "--text", "Must not save locally."],
                    ["memory", "forget", "--root", str(root), mid],
                    ["memory", "promote", "--root", str(root), "--id", mid, "--wiki-path", "notes/blocked-promo.md", "--file", str(draft)],
                ]
                for label, extra_tok in (("missing", None), ("wrong", "wrong-tok-999")):
                    env = os.environ.copy()
                    env.pop("KURA_TOKEN", None)
                    env.pop("KURA_SERVER_URL", None)
                    if extra_tok is not None:
                        env["KURA_TOKEN"] = extra_tok
                    for cmd in cases:
                        r = run_cmd([str(self.bin), *cmd], env=env)
                        self.assertEqual(r.returncode, 1, msg=f"{label} {cmd}: stdout={r.stdout} stderr={r.stderr}")
                        self.assertIn("auth", (r.stdout + r.stderr).lower(), msg=f"{label} {cmd}: {r.stderr}")

                # Zero local mutations occurred.
                st_prop, _ = _http_req(
                    f"{base_url}/api/soul/proposal",
                    method="POST",
                    body=json.dumps({"base_sha256": "x", "content": "# Trimmed\n"}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                )
                self.assertEqual(st_prop, 401)
                self.assertFalse((root / "notes" / "blocked-note.md").exists())
                self.assertFalse((root / "notes" / "blocked-promo.md").exists())
                inbox_files = list((root / "inbox").glob("*.md")) if (root / "inbox").exists() else []
                self.assertEqual(inbox_files, [])
                self.assertNotIn("blocked-log", (root / "log.md").read_text(encoding="utf-8"))
                m_check = run_cmd([str(self.bin), "--local", "memory", "read", mid, "--root", str(root), "--json"])
                self.assertEqual(m_check.returncode, 0, m_check.stderr)
                self.assertEqual(json.loads(m_check.stdout)["memory"]["state"], "active")

                # Explicit --local still works without token.
                env_no_tok = os.environ.copy()
                env_no_tok.pop("KURA_TOKEN", None)
                r_loc = run_cmd([str(self.bin), "--local", "log", "--root", str(root), "--verb", "query", "--summary", "local-ok"], env=env_no_tok)
                self.assertEqual(r_loc.returncode, 0, r_loc.stderr)
            finally:
                proc.send_signal(signal.SIGTERM)
                self.assertEqual(proc.wait(timeout=5.0), 0)

    def test_no_soul_prompt_disables_hints_and_sigterm_exits_promptly(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kura-no-soul-prompt-") as td:
            base = Path(td)
            root = base / "wiki"
            seed_synthetic_wiki(root)
            (root / "soul.md").write_text("# Huge\n" + ("a" * 5000) + "\n", encoding="utf-8")
            cfg = base / "soul.json"
            cfg.write_text(json.dumps({
                "version": 1, "root": str(root), "warn_chars": 100,
                "targets": [{"agent": "claude", "path": str(base / "CLAUDE.md"), "mode": "fence", "enabled": True}],
            }), encoding="utf-8")
            proc, base_url = _spawn_http_server([
                str(self.bin), "serve", "--root", str(root), "--host", "127.0.0.1", "--port", "0",
                "--soul-config", str(cfg), "--no-soul-prompt",
            ])
            try:
                st_h, h_raw = _http_req(f"{base_url}/health")
                self.assertEqual(st_h, 200)
                sb = json.loads(h_raw)["soul_backrun"]
                self.assertFalse(sb["enabled"])
                self.assertEqual(sb["mode"], "disabled")
                st, r_raw = _http_req(
                    f"{base_url}/api/recall",
                    method="POST",
                    body=json.dumps({"query": "trigger", "mode": "strict"}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                )
                self.assertEqual(st, 200)
                self.assertEqual(json.loads(r_raw).get("warnings", []), [])
                t0 = time.monotonic()
                proc.send_signal(signal.SIGTERM)
                rc = proc.wait(timeout=4.0)
                self.assertEqual(rc, 0)
                self.assertLess(time.monotonic() - t0, 3.0)
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=2.0)

    def test_soul_add_unit_clearing_per_target_without_override_and_env_bypass(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kura-soul-units-") as td:
            base = Path(td)
            root = base / "wiki"
            home = base / "home"
            (home / ".claude").mkdir(parents=True)
            seed_synthetic_wiki(root)
            (root / "soul.md").write_text("x" * 200 + "\n", encoding="utf-8")
            env = os.environ.copy()
            env["HOME"] = str(home)
            env.pop("KURA_SOUL_CONFIG", None)

            cfg = base / "soul.json"
            self.assertEqual(run_cmd([str(self.bin), "soul", "init", "--root", str(root), "--config", str(cfg)], env=env).returncode, 0)
            # Removed --warn-bytes flag exits 2; --warn-chars persists cleanly.
            r_old = run_cmd([str(self.bin), "soul", "add", "claude", "--warn-bytes", "500", "--config", str(cfg)], env=env)
            self.assertEqual(r_old.returncode, 2)
            r_old_st = run_cmd([str(self.bin), "soul", "status", "--warn-bytes", "500", "--config", str(cfg)], env=env)
            self.assertEqual(r_old_st.returncode, 2)
            r_sw = run_cmd([str(self.bin), "soul", "add", "claude", "--warn-chars", "50", "--config", str(cfg), "--json"], env=env)
            self.assertEqual(r_sw.returncode, 0, r_sw.stderr)
            ct = next(t for t in json.loads(r_sw.stdout)["targets"] if t["agent"] == "claude")
            self.assertEqual(ct["warn_chars"], 50)
            self.assertNotIn("warn_bytes", ct)

            # Daemon running with default soul config must be bypassed when caller sets KURA_SOUL_CONFIG.
            proc, base_url = _spawn_http_server([
                str(self.bin), "serve", "--root", str(root), "--host", "127.0.0.1", "--port", "0",
            ])
            try:
                disc = root / ".cache" / "kura-serve.json"
                for _ in range(40):
                    if disc.exists():
                        break
                    time.sleep(0.05)
                # /api/soul/sync is 403 without --soul-sync.
                st_sync, _ = _http_req(f"{base_url}/api/soul/sync", method="POST")
                self.assertEqual(st_sync, 403)

                # With KURA_SOUL_CONFIG pointing to 50-char claude override (no soul/claude.md), validate warns!
                env_cfg = env.copy()
                env_cfg["KURA_SOUL_CONFIG"] = str(cfg)
                rv = run_cmd([str(self.bin), "validate", "--root", str(root), "--no-strict-graph", "--json"], env=env_cfg)
                self.assertEqual(rv.returncode, 0, rv.stderr)
                self.assertTrue(any("50-char" in w for w in json.loads(rv.stdout)["warnings"]))
                rm = run_cmd([str(self.bin), "maintain", "--root", str(root), "--json"], env=env_cfg)
                self.assertEqual(rm.returncode, 0, rm.stderr)
                self.assertTrue(any(a["category"] == "soul_budget" for a in json.loads(rm.stdout)["action_items"]))

                # Tampered remote discovery URL is ignored cleanly.
                disc.write_text(json.dumps({"pid": proc.pid, "url": "http://198.51.100.1:7331", "root": str(root), "auth_required": False}), encoding="utf-8")
                rs = run_cmd([str(self.bin), "search", "alpha", "--root", str(root), "--json"], env=env)
                self.assertEqual(rs.returncode, 0, rs.stderr)
            finally:
                proc.send_signal(signal.SIGTERM)
                self.assertEqual(proc.wait(timeout=5.0), 0)

    def test_recall_exceeds_8192_and_zero_budget_is_unlimited(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kura-recall-unlim-") as td:
            root = Path(td) / "wiki"
            seed_synthetic_wiki(root)
            for i in range(6):
                body = f"recallunlimmarker entry {i} " + ("detail " * 260)
                r = run_cmd([str(self.bin), "memory", "save", "--root", str(root), "--text", body, "--force"])
                self.assertEqual(r.returncode, 0, r.stderr)
            for i in range(4):
                p = Path(td) / f"w{i}.md"
                p.write_text(make_note_md(f"unlim-w-{i}", f"Unlim {i}", "recallunlimmarker " + ("wiki " * 400) + "\n"), encoding="utf-8")
                self.assertEqual(run_cmd([str(self.bin), "write", f"notes/unlim-w-{i}.md", "--file", str(p), "--root", str(root)]).returncode, 0)

            r_def = run_cmd([str(self.bin), "recall", "recallunlimmarker", "--root", str(root), "--mode", "recall", "--json"])
            self.assertEqual(r_def.returncode, 0, r_def.stderr)
            dd = json.loads(r_def.stdout)
            self.assertEqual(dd["budget_bytes"], 24576)
            self.assertGreater(dd["used_bytes"], 8192)

            (root / "kura.json").write_text(json.dumps({"version": 1, "limits": {"recall": {"default_budget_bytes": 0}}}), encoding="utf-8")
            r_z = run_cmd([str(self.bin), "recall", "recallunlimmarker", "--root", str(root), "--mode", "recall", "--json"])
            self.assertEqual(r_z.returncode, 0, r_z.stderr)
            dz = json.loads(r_z.stdout)
            self.assertEqual(dz["budget_bytes"], 0)
            self.assertFalse(dz["truncated"])
            self.assertGreater(dz["used_bytes"], 8192)

    def test_discovery_0600_boot_nonce_sync_index_and_explicit_read_auth(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kura-disc-nonce-") as td:
            root = Path(td) / "wiki"
            seed_synthetic_wiki(root)
            tok = "nonce-auth-tok-22"
            proc, base_url = _spawn_http_server([
                str(self.bin), "serve", "--root", str(root), "--host", "127.0.0.1", "--port", "0", "--token", tok,
            ])
            try:
                disc = root / ".cache" / "kura-serve.json"
                for _ in range(40):
                    if disc.exists():
                        break
                    time.sleep(0.05)
                self.assertTrue(disc.exists())
                self.assertEqual(stat.S_IMODE(disc.stat().st_mode), 0o600)
                sf = json.loads(disc.read_text(encoding="utf-8"))
                nonce = sf.get("boot_nonce", "")
                self.assertTrue(len(nonce) >= 16, msg=f"unexpected boot_nonce: {sf}")

                st_h, h_raw = _http_req(f"{base_url}/health")
                self.assertEqual(st_h, 200)
                health = json.loads(h_raw)
                expected_sha = hashlib.sha256(nonce.encode("utf-8")).hexdigest()
                self.assertEqual(health.get("boot_nonce_sha256"), expected_sha)

                # sync-index forwards through daemon with valid token.
                env_ok = os.environ.copy()
                env_ok.pop("KURA_SERVER_URL", None)
                env_ok["KURA_TOKEN"] = tok
                rs = run_cmd([str(self.bin), "sync-index", "--root", str(root), "--json"], env=env_ok)
                self.assertEqual(rs.returncode, 0, msg=f"stdout={rs.stdout} stderr={rs.stderr}")
                self.assertTrue(json.loads(rs.stdout)["index_md"]["ok"])

                # Explicit KURA_SERVER_URL + wrong token fails closed on read-only CLI commands.
                env_bad = os.environ.copy()
                env_bad["KURA_SERVER_URL"] = base_url
                env_bad["KURA_TOKEN"] = "wrong-token"
                read_cmds = [
                    ["search", "alpha", "--root", str(root), "--json"],
                    ["list", "--root", str(root), "--json"],
                    ["validate", "--root", str(root), "--no-strict-graph", "--json"],
                    ["stats", "--root", str(root), "--json"],
                    ["recall", "alpha", "--root", str(root), "--json"],
                ]
                for cmd in read_cmds:
                    r = run_cmd([str(self.bin), *cmd], env=env_bad)
                    self.assertEqual(r.returncode, 1, msg=f"{cmd}: stdout={r.stdout} stderr={r.stderr}")
                    self.assertIn("auth", (r.stdout + r.stderr).lower(), msg=f"{cmd}: {r.stderr}")

                # Tampered boot_nonce causes discovery to reject the daemon and fall back cleanly.
                sf["boot_nonce"] = "tampered-nonce-0000000000000000"
                disc.write_text(json.dumps(sf), encoding="utf-8")
                env_no_tok = os.environ.copy()
                env_no_tok.pop("KURA_SERVER_URL", None)
                env_no_tok.pop("KURA_TOKEN", None)
                r_fb = run_cmd([str(self.bin), "search", "alpha", "--root", str(root), "--json"], env=env_no_tok)
                self.assertEqual(r_fb.returncode, 0, msg=f"stdout={r_fb.stdout} stderr={r_fb.stderr}")
            finally:
                proc.send_signal(signal.SIGTERM)
                self.assertEqual(proc.wait(timeout=5.0), 0)


if __name__ == "__main__":
    unittest.main()
