"""End-to-end tests for kura init/list/log CLI and live Streamable HTTP MCP server."""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import tempfile
import urllib.error
import urllib.request
import unittest
from pathlib import Path

from e2e_helpers import make_note_md, resolve_kura_bin, run_cmd


def _http_req(
    url: str,
    *,
    method: str = "GET",
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], str]:
    req = urllib.request.Request(url, data=body, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10.0) as resp:
            hdrs = {k.lower(): v for k, v in resp.headers.items()}
            return resp.status, hdrs, resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        hdrs = {k.lower(): v for k, v in exc.headers.items()}
        return exc.code, hdrs, exc.read().decode("utf-8")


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


class KuraHttpAndCatalogE2ETests(unittest.TestCase):
    def setUp(self) -> None:
        self.bin = resolve_kura_bin()

    def test_init_write_list_log_validate_cli_lifecycle(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kura-init-") as td:
            root = Path(td) / "wiki"
            r_init = run_cmd([str(self.bin), "init", "--root", str(root), "--title", "Standalone Wiki", "--json"])
            self.assertEqual(r_init.returncode, 0, r_init.stderr)
            self.assertTrue(json.loads(r_init.stdout)["ok"])
            self.assertEqual(run_cmd([str(self.bin), "validate", "--root", str(root), "--strict-graph"]).returncode, 0)

            draft = Path(td) / "draft.md"
            draft.write_text(make_note_md("first-note", "First Note", "Standalone body.\n"), encoding="utf-8")
            r_wr = run_cmd([str(self.bin), "write", "notes/first-note.md", "--file", str(draft), "--root", str(root)])
            self.assertEqual(r_wr.returncode, 0, r_wr.stderr)

            r_ls = run_cmd([str(self.bin), "list", "--root", str(root), "--domain", "notes", "--json"])
            self.assertEqual(r_ls.returncode, 0, r_ls.stderr)
            ls_data = json.loads(r_ls.stdout)
            self.assertEqual(ls_data["total"], 1)
            self.assertEqual(ls_data["pages"][0]["id"], "first-note")

            r_log = run_cmd([
                str(self.bin), "log", "--root", str(root),
                "--verb", "ingest", "--summary", "added first-note", "--detail", "CLI lifecycle check", "--json",
            ])
            self.assertEqual(r_log.returncode, 0, r_log.stderr)
            self.assertTrue(json.loads(r_log.stdout)["ok"])

            r_val = run_cmd([str(self.bin), "validate", "--root", str(root), "--no-strict-graph"])
            self.assertEqual(r_val.returncode, 0, r_val.stderr)

    def test_serve_non_loopback_refused_without_token(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kura-refuse-") as td:
            r1 = run_cmd([str(self.bin), "serve", "--root", td, "--host", "0.0.0.0", "--port", "0"])
            self.assertEqual(r1.returncode, 2)
            r2 = run_cmd([str(self.bin), "mcp", "--root", td, "--port", "9999"])
            self.assertEqual(r2.returncode, 2)
            self.assertIn("unknown command: mcp", r2.stderr)

    def test_live_serve_streamable_http_mcp_auth_and_rest_api(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kura-http-") as td:
            root = Path(td) / "wiki"
            self.assertEqual(run_cmd([str(self.bin), "init", "--root", str(root)]).returncode, 0)
            tok = "test-bearer-token-123"
            proc, base = _spawn_http_server([
                str(self.bin), "serve", "--root", str(root), "--host", "127.0.0.1", "--port", "0", "--token", tok,
            ])
            try:
                auth = {"Authorization": f"Bearer {tok}"}

                # Health endpoint is public.
                st, _, body = _http_req(f"{base}/health")
                self.assertEqual(st, 200)
                self.assertTrue(json.loads(body)["ok"])

                # Auth enforced on /mcp and /api/*.
                st, _, _ = _http_req(f"{base}/mcp", method="POST", body=b'{"jsonrpc":"2.0","id":1,"method":"ping"}', headers={"Content-Type": "application/json"})
                self.assertEqual(st, 401)
                st, _, _ = _http_req(f"{base}/api/pages")
                self.assertEqual(st, 401)

                # Streamable HTTP MCP: dual Accept, Mcp-Session-Id handshake, DELETE -> 404, 2026-07-28 discover, 406/415, bad JSON (400).
                dual_hdr = {**auth, "Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
                st, _, _ = _http_req(
                    f"{base}/mcp", method="POST",
                    body=b'{"jsonrpc":"2.0","id":1,"method":"ping"}',
                    headers={**auth, "Content-Type": "application/json", "Accept": "application/json"},
                )
                self.assertEqual(st, 406)
                st, _, _ = _http_req(
                    f"{base}/mcp", method="POST",
                    body=b"plain",
                    headers={**auth, "Content-Type": "text/plain", "Accept": "application/json, text/event-stream"},
                )
                self.assertEqual(st, 415)

                st, hdrs, body = _http_req(
                    f"{base}/mcp", method="POST",
                    body=b'{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-11-25","capabilities":{},"clientInfo":{"name":"e2e","version":"1"}}}',
                    headers=dual_hdr,
                )
                self.assertEqual(st, 200, body)
                self.assertIn("application/json", hdrs.get("content-type", ""))
                self.assertIn("resources", json.loads(body)["result"]["capabilities"])
                sid = hdrs.get("mcp-session-id", "")
                self.assertTrue(sid, hdrs)
                sess_hdr = {**dual_hdr, "Mcp-Session-Id": sid}

                st, _, _ = _http_req(
                    f"{base}/mcp", method="POST",
                    body=b'{"jsonrpc":"2.0","method":"notifications/initialized"}',
                    headers=sess_hdr,
                )
                self.assertEqual(st, 202)
                st, hdrs, body = _http_req(
                    f"{base}/mcp", method="POST",
                    body=b'{"jsonrpc":"2.0","id":2,"method":"ping"}',
                    headers=sess_hdr,
                )
                self.assertEqual(st, 200, body)
                self.assertEqual(json.loads(body)["result"], {})
                self.assertEqual(_http_req(f"{base}/mcp", method="GET", headers=auth)[0], 406)
                st, _, body = _http_req(f"{base}/mcp", method="POST", body=b"[]", headers=dual_hdr)
                self.assertEqual(st, 400)
                self.assertEqual(json.loads(body)["error"]["code"], -32600)

                # Modern 2026-07-28 server/discover works without Mcp-Session-Id.
                meta26 = {
                    "io.modelcontextprotocol/protocolVersion": "2026-07-28",
                    "io.modelcontextprotocol/clientInfo": {"name": "e2e", "version": "1"},
                    "io.modelcontextprotocol/clientCapabilities": {},
                }
                st, _, body = _http_req(
                    f"{base}/mcp", method="POST",
                    body=json.dumps({"jsonrpc": "2.0", "id": 9, "method": "server/discover", "params": {"_meta": meta26}}).encode("utf-8"),
                    headers=dual_hdr,
                )
                self.assertEqual(st, 200, body)
                self.assertIn("2026-07-28", json.loads(body)["result"]["supportedVersions"])

                # REST write (two notes so rare term has positive IDF) -> list -> search -> read -> resources/read -> log -> inbox.
                doc = make_note_md("http-note", "HTTP Note", "UniqueTokenQuokka body.\n")
                st, _, body = _http_req(
                    f"{base}/api/write", method="POST",
                    body=json.dumps({"path": "notes/http-note.md", "content": doc}).encode("utf-8"),
                    headers={**auth, "Content-Type": "application/json"},
                )
                self.assertEqual(st, 200, body)
                sha1 = json.loads(body)["new_sha256"]

                for idx_i in range(3):
                    od = make_note_md(f"filler-{idx_i}", f"Filler {idx_i}", "Unrelated filler text.\n")
                    st_f, _, _ = _http_req(
                        f"{base}/api/write", method="POST",
                        body=json.dumps({"path": f"notes/filler-{idx_i}.md", "content": od}).encode("utf-8"),
                        headers={**auth, "Content-Type": "application/json"},
                    )
                    self.assertEqual(st_f, 200)

                # Stale CAS returns 409.
                st, _, _ = _http_req(
                    f"{base}/api/write", method="POST",
                    body=json.dumps({"path": "notes/http-note.md", "content": doc, "expected_sha256": "0" * 64}).encode("utf-8"),
                    headers={**auth, "Content-Type": "application/json"},
                )
                self.assertEqual(st, 409)

                st, _, body = _http_req(f"{base}/api/search?q=UniqueTokenQuokka", headers=auth)
                self.assertEqual(st, 200, body)
                self.assertEqual(json.loads(body)["results"][0]["id"], "http-note")

                st, _, body = _http_req(f"{base}/api/page?target=http-note", headers=auth)
                self.assertEqual(st, 200)
                self.assertEqual(json.loads(body)["sha256"], sha1)

                st, _, body = _http_req(
                    f"{base}/mcp", method="POST",
                    body=b'{"jsonrpc":"2.0","id":3,"method":"resources/read","params":{"uri":"kura://page/http-note"}}',
                    headers=sess_hdr,
                )
                self.assertEqual(st, 200, body)
                self.assertIn("UniqueTokenQuokka", json.loads(body)["result"]["contents"][0]["text"])

                self.assertEqual(_http_req(f"{base}/mcp", method="DELETE", headers={**auth, "Mcp-Session-Id": sid})[0], 204)
                st, _, _ = _http_req(
                    f"{base}/mcp", method="POST",
                    body=b'{"jsonrpc":"2.0","id":4,"method":"ping"}',
                    headers=sess_hdr,
                )
                self.assertEqual(st, 404)

                st, _, body = _http_req(
                    f"{base}/api/log", method="POST",
                    body=json.dumps({"verb": "query", "summary": "http smoke"}).encode("utf-8"),
                    headers={**auth, "Content-Type": "application/json"},
                )
                self.assertEqual(st, 200)
            finally:
                proc.send_signal(signal.SIGTERM)
                rc = proc.wait(timeout=5.0)
                self.assertEqual(rc, 0)

    def test_live_serve_http_mode_origin_guard(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kura-mcph-") as td:
            root = Path(td) / "wiki"
            self.assertEqual(run_cmd([str(self.bin), "init", "--root", str(root)]).returncode, 0)
            proc, base = _spawn_http_server([
                str(self.bin), "serve", "--root", str(root), "--port", "0",
            ])
            try:
                disc_body = json.dumps({
                    "jsonrpc": "2.0", "id": 1, "method": "server/discover",
                    "params": {"_meta": {
                        "io.modelcontextprotocol/protocolVersion": "2026-07-28",
                        "io.modelcontextprotocol/clientInfo": {"name": "e2e", "version": "1"},
                        "io.modelcontextprotocol/clientCapabilities": {},
                    }},
                }).encode("utf-8")
                dual_acc = "application/json, text/event-stream"
                st, _, _ = _http_req(
                    f"{base}/mcp", method="POST",
                    body=disc_body,
                    headers={"Content-Type": "application/json", "Accept": dual_acc, "Origin": "https://evil.example"},
                )
                self.assertEqual(st, 403)
                st, _, _ = _http_req(
                    f"{base}/mcp", method="POST",
                    body=disc_body,
                    headers={"Content-Type": "application/json", "Accept": dual_acc, "Origin": "http://127.0.0.1:1234"},
                )
                self.assertEqual(st, 200)
            finally:
                proc.send_signal(signal.SIGTERM)
                self.assertEqual(proc.wait(timeout=5.0), 0)

    def test_on_demand_maintain_and_soul_sync_without_scheduler(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kura-nosched-e2e-") as td:
            base = Path(td)
            root = base / "wiki"
            self.assertEqual(run_cmd([str(self.bin), "init", "--root", str(root)]).returncode, 0)
            (root / "soul.md").write_text("# Soul\nOn-demand synced.\n", encoding="utf-8")
            target = base / "CLAUDE.md"
            cfg = base / "soul.json"
            cfg.write_text(json.dumps({
                "version": 1,
                "root": str(root),
                "targets": [{"agent": "claude", "path": str(target), "mode": "fence", "enabled": True, "frontmatter": ""}],
            }), encoding="utf-8")
            proc, base_url = _spawn_http_server([
                str(self.bin), "serve", "--root", str(root), "--host", "127.0.0.1", "--port", "0",
                "--soul-sync", "--soul-config", str(cfg),
            ])
            try:
                st_h, _, raw_h = _http_req(f"{base_url}/health")
                self.assertEqual(st_h, 200)
                self.assertNotIn("scheduler", json.loads(raw_h))
                st_api, _, _ = _http_req(f"{base_url}/api/scheduler")
                self.assertEqual(st_api, 404)
                st_m, _, raw_m = _http_req(f"{base_url}/api/maintain", method="POST", body=b"{}")
                self.assertEqual(st_m, 200)
                self.assertTrue(json.loads(raw_m)["ok"])
                st_s, _, raw_s = _http_req(f"{base_url}/api/soul/sync", method="POST")
                self.assertEqual(st_s, 200)
                self.assertEqual(json.loads(raw_s)["changed"], 1)
                self.assertIn("On-demand synced.", target.read_text(encoding="utf-8"))
            finally:
                proc.send_signal(signal.SIGTERM)
                self.assertEqual(proc.wait(timeout=3.0), 0)

    def test_daemon_first_cli_discovery_forwarding_and_isolation(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kura-daemon-e2e-") as td:
            base = Path(td)
            root = base / "wiki"
            other = base / "other"
            self.assertEqual(run_cmd([str(self.bin), "init", "--root", str(root)]).returncode, 0)
            self.assertEqual(run_cmd([str(self.bin), "init", "--root", str(other)]).returncode, 0)
            seed_page = base / "page.md"
            seed_page.write_text(
                "---\nid: daemon-note\ntitle: Daemon Note\ndomain: notes\nkind: note\n"
                "status: active\nconfidence: high\nupdated: 2026-12-27\nsummary: Daemon test\ntags: [daemon]\n---\n\n# Daemon Note\n\nAlpha daemon marker.\n",
                encoding="utf-8",
            )
            self.assertEqual(run_cmd([str(self.bin), "write", "notes/daemon-note.md", "--file", str(seed_page), "--root", str(root)]).returncode, 0)
            proc, base_url = _spawn_http_server([
                str(self.bin), "serve", "--root", str(root), "--host", "127.0.0.1", "--port", "0", "--token", "secret-tok",
            ])
            disc = root / ".cache" / "kura-serve.json"
            try:
                import time
                for _ in range(40):
                    if disc.exists():
                        break
                    time.sleep(0.05)
                self.assertTrue(disc.exists())
                disc_data = json.loads(disc.read_text(encoding="utf-8"))
                self.assertTrue(disc_data["auth_required"])
                self.assertNotIn("secret-tok", disc.read_text(encoding="utf-8"))
                self.assertEqual(disc_data["url"], base_url)

                # With KURA_TOKEN set, CLI search/recall/stats forward transparently to daemon
                env_tok = os.environ.copy()
                env_tok["KURA_TOKEN"] = "secret-tok"
                rs = run_cmd([str(self.bin), "search", "Alpha daemon marker", "--root", str(root), "--json"], env=env_tok)
                self.assertEqual(rs.returncode, 0, rs.stderr)
                self.assertGreaterEqual(len(json.loads(rs.stdout)["results"]), 1)
                rr = run_cmd([str(self.bin), "recall", "Alpha daemon marker", "--root", str(root), "--json"], env=env_tok)
                self.assertEqual(rr.returncode, 0, rr.stderr)
                self.assertTrue(json.loads(rr.stdout)["ok"])
                rst = run_cmd([str(self.bin), "stats", "--root", str(root), "--json"], env=env_tok)
                self.assertEqual(rst.returncode, 0, rst.stderr)
                self.assertGreaterEqual(json.loads(rst.stdout)["search_calls"], 1)

                # --local bypasses daemon even with KURA_SERVER_URL pointing to it
                env_loc = env_tok.copy()
                env_loc["KURA_SERVER_URL"] = base_url
                rl = run_cmd([str(self.bin), "--local", "search", "Alpha daemon marker", "--root", str(root), "--json"], env=env_loc)
                self.assertEqual(rl.returncode, 0, rl.stderr)
                self.assertGreaterEqual(len(json.loads(rl.stdout)["results"]), 1)

                # Different --root never forwards to mismatched daemon
                ro = run_cmd([str(self.bin), "search", "Alpha daemon marker", "--root", str(other), "--json"], env=env_loc)
                self.assertEqual(ro.returncode, 0, ro.stderr)
                self.assertEqual(len(json.loads(ro.stdout)["results"]), 0)
            finally:
                proc.send_signal(signal.SIGTERM)
                self.assertEqual(proc.wait(timeout=5.0), 0)
            self.assertFalse(disc.exists())

    def test_kura_json_unified_soft_hard_limits_and_recall_budget(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kura-limits-e2e-") as td:
            base = Path(td)
            root = base / "wiki"
            self.assertEqual(run_cmd([str(self.bin), "init", "--root", str(root)]).returncode, 0)

            # Default recall budget is 24576 without kura.json
            rd0 = run_cmd([str(self.bin), "recall", "anything", "--root", str(root), "--json"])
            self.assertEqual(rd0.returncode, 0, rd0.stderr)
            self.assertEqual(json.loads(rd0.stdout)["budget_bytes"], 24576)

            # L2 soft warning (>800 lines, >32768 chars) succeeds on write and validate
            head = (
                "---\nid: long-guide\ntitle: Long Guide\ndomain: notes\nkind: note\n"
                "status: active\nconfidence: high\nupdated: 2026-12-27\ntags: [limits]\n---\n\n"
            )
            soft_page = base / "long-guide.md"
            soft_page.write_text(head + ("line\n" * 820) + ("a" * 33000) + "\n", encoding="utf-8")
            ws = run_cmd([str(self.bin), "write", "notes/long-guide.md", "--file", str(soft_page), "--root", str(root)])
            self.assertEqual(ws.returncode, 0, ws.stderr)
            self.assertIn("WARN:", ws.stderr)
            self.assertIn("L2 budget", ws.stderr)
            vv = run_cmd([str(self.bin), "validate", "--root", str(root), "--no-strict-graph", "--json"])
            self.assertEqual(vv.returncode, 0, vv.stderr)
            vdata = json.loads(vv.stdout)
            self.assertTrue(vdata["ok"])
            self.assertTrue(any("L2 budget" in w for w in vdata["warnings"]))

            # L2 hard byte cap (>262144 B) is rejected
            huge_page = base / "huge.md"
            huge_page.write_text(head.replace("long-guide", "huge") + ("z" * 263000) + "\n", encoding="utf-8")
            wh = run_cmd([str(self.bin), "write", "notes/huge.md", "--file", str(huge_page), "--root", str(root)])
            self.assertNotEqual(wh.returncode, 0)
            self.assertIn("exceeds hard byte limit", wh.stderr)

            # Custom kura.json overrides recall budget, soul warn_chars, and wiki hard_max_bytes
            (root / "kura.json").write_text(json.dumps({
                "version": 1,
                "limits": {
                    "soul": {"warn_chars": 50},
                    "wiki": {"hard_max_bytes": 500},
                    "recall": {"default_budget_bytes": 12345},
                },
            }), encoding="utf-8")
            (root / "soul.md").write_text("s" * 80 + "\n", encoding="utf-8")
            rd1 = run_cmd([str(self.bin), "recall", "anything", "--root", str(root), "--json"])
            self.assertEqual(rd1.returncode, 0, rd1.stderr)
            self.assertEqual(json.loads(rd1.stdout)["budget_bytes"], 12345)
            v_ov = run_cmd([str(self.bin), "validate", "--root", str(root), "--strict-graph", "--json"])
            vd_ov = json.loads(v_ov.stdout)
            self.assertFalse(vd_ov["ok"])
            self.assertTrue(any("50-char L0 budget" in w for w in vd_ov["warnings"]))

            # Invalid kura.json fails validate cleanly
            (root / "kura.json").write_text("{broken", encoding="utf-8")
            v_bad = run_cmd([str(self.bin), "validate", "--root", str(root), "--strict-graph", "--json"])
            self.assertNotEqual(v_bad.returncode, 0)
            self.assertFalse(json.loads(v_bad.stdout)["ok"])


if __name__ == "__main__":
    unittest.main()
