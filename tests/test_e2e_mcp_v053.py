"""End-to-end tests covering v0.5.2/v0.5.3 MCP 2025-06-18, qvec LRU, circuit breaker, atomic swap, and delta IDF."""

from __future__ import annotations

import http.server
import json
import math
import os
import re
import signal
import sqlite3
import subprocess
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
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
            return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        return exc.code, {k.lower(): v for k, v in exc.headers.items()}, exc.read().decode("utf-8")


def _mcp_call(
    base_url: str,
    req_id: int,
    method: str,
    params: dict[str, object] | None = None,
    session_id: str | None = None,
) -> dict[str, object]:
    payload: dict[str, object] = {"jsonrpc": "2.0", "id": req_id, "method": method}
    if session_id is None and method != "initialize":
        p: dict[str, object] = dict(params or {})
        p.setdefault("_meta", {
            "io.modelcontextprotocol/protocolVersion": "2026-07-28",
            "io.modelcontextprotocol/clientInfo": {"name": "e2e", "version": "1"},
            "io.modelcontextprotocol/clientCapabilities": {},
        })
        payload["params"] = p
    elif params is not None:
        payload["params"] = params
    hdrs = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    if session_id:
        hdrs["Mcp-Session-Id"] = session_id
    status, _, raw = _http_req(
        f"{base_url}/mcp",
        method="POST",
        body=json.dumps(payload).encode("utf-8"),
        headers=hdrs,
    )
    assert status == 200, f"unexpected HTTP {status}: {raw}"
    return json.loads(raw)


def _spawn_server(argv: list[str], env: dict[str, str] | None = None) -> tuple[subprocess.Popen[str], str]:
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


def _stop_server(proc: subprocess.Popen[str]) -> None:
    if proc.poll() is not None:
        return
    proc.send_signal(signal.SIGTERM)
    try:
        proc.wait(timeout=5.0)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5.0)


def _norm(vec: list[float]) -> list[float]:
    s = math.sqrt(sum(x * x for x in vec))
    return [x / s for x in vec] if s > 0.0 else vec


class _ControllableEmbedServer:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.fail_mode = False
        parent = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: object) -> None:
                return

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or "0")
                raw = self.rfile.read(length)
                body = json.loads(raw.decode("utf-8"))
                texts = [str(t) for t in body.get("texts", [])]
                parent.calls.append(texts)
                if parent.fail_mode:
                    msg = b'{"error":"forced failure"}'
                    self.send_response(500)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(msg)))
                    self.end_headers()
                    self.wfile.write(msg)
                    return
                embs = []
                for t in texts:
                    low = t.lower()
                    if "nvme" in low or "persistence" in low:
                        embs.append(_norm([1.0, 0.1, 0.0, 0.0]))
                    elif "mesh" in low or "routing" in low:
                        embs.append(_norm([0.0, 1.0, 0.1, 0.0]))
                    else:
                        embs.append(_norm([0.0, 0.0, 1.0, 0.1]))
                resp = json.dumps({"embeddings": embs}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(resp)))
                self.end_headers()
                self.wfile.write(resp)

        self._srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._srv.server_address[1]}/embed"
        self._thread = threading.Thread(target=self._srv.serve_forever, daemon=True)

    def __enter__(self) -> _ControllableEmbedServer:
        self._thread.start()
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self._srv.shutdown()
        self._srv.server_close()


def _read_vec_meta(root: Path) -> tuple[str, int]:
    db_path = root / ".cache" / "kura-vectors.sqlite"
    con = sqlite3.connect(str(db_path))
    try:
        row = con.execute("SELECT val FROM vec_meta WHERE key = 'space_key' LIMIT 1").fetchone()
        cnt = con.execute("SELECT COUNT(*) FROM vec_items").fetchone()
        return (str(row[0]) if row else "", int(cnt[0]) if cnt else 0)
    finally:
        con.close()


class TestKuraV053E2E(unittest.TestCase):
    def setUp(self) -> None:
        self.bin = resolve_kura_bin()

    def test_mcp_2025_06_18_annotations_structured_content_and_error_codes(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kura-v053-mcp-") as td:
            root = Path(td) / "wiki"
            self.assertEqual(run_cmd([str(self.bin), "init", "--root", str(root), "--title", "MCP 2025"]).returncode, 0)
            proc, base = _spawn_server([str(self.bin), "serve", "--root", str(root), "--host", "127.0.0.1", "--port", "0"])
            try:
                st_init, hdrs_init, raw_init = _http_req(
                    f"{base}/mcp",
                    method="POST",
                    body=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "e2e", "version": "1"}}}).encode("utf-8"),
                    headers={"Content-Type": "application/json", "Accept": "application/json, text/event-stream"},
                )
                self.assertEqual(st_init, 200, raw_init)
                init_r = json.loads(raw_init)
                sid = hdrs_init.get("mcp-session-id", "")
                self.assertTrue(sid, hdrs_init)
                self.assertEqual(init_r["result"]["protocolVersion"], "2025-06-18")
                self.assertEqual(init_r["result"]["serverInfo"]["name"], "kura")
                st_n, _, _ = _http_req(
                    f"{base}/mcp",
                    method="POST",
                    body=b'{"jsonrpc":"2.0","method":"notifications/initialized"}',
                    headers={"Content-Type": "application/json", "Accept": "application/json, text/event-stream", "Mcp-Session-Id": sid},
                )
                self.assertEqual(st_n, 202)

                tl = _mcp_call(base, 2, "tools/list", session_id=sid)
                tools = tl["result"]["tools"]
                self.assertEqual(len(tools), 16)
                by_name = {t["name"]: t for t in tools}
                self.assertTrue(all(isinstance(t.get("annotations"), dict) for t in tools))
                self.assertTrue(by_name["wiki_search"]["annotations"]["readOnlyHint"])
                self.assertNotIn("rebuild", by_name["wiki_search"]["inputSchema"]["properties"])
                self.assertNotIn("no_cache", by_name["wiki_search"]["inputSchema"]["properties"])
                self.assertTrue(by_name["memory_forget"]["annotations"]["destructiveHint"])

                bad_rb = _mcp_call(base, 3, "tools/call", {"name": "wiki_search", "arguments": {"query": "x", "rebuild": True}}, session_id=sid)
                self.assertEqual(bad_rb["error"]["code"], -32602)
                bad_nc = _mcp_call(base, 4, "tools/call", {"name": "wiki_search", "arguments": {"query": "x", "no_cache": True}}, session_id=sid)
                self.assertEqual(bad_nc["error"]["code"], -32602)

                note = make_note_md("demo-a", "Demo A", "Alpha body.\n")
                wr = _mcp_call(base, 5, "tools/call", {"name": "wiki_write", "arguments": {"path": "notes/demo-a.md", "content": note}}, session_id=sid)
                self.assertEqual(json.loads(wr["result"]["content"][0]["text"]), wr["result"]["structuredContent"])
                self.assertFalse(wr["result"].get("isError", False))

                wl = _mcp_call(base, 6, "tools/call", {"name": "wiki_list", "arguments": {}}, session_id=sid)
                self.assertEqual(json.loads(wl["result"]["content"][0]["text"]), wl["result"]["structuredContent"])

                rc = _mcp_call(base, 7, "tools/call", {"name": "kura_recall", "arguments": {"query": "Alpha"}}, session_id=sid)
                self.assertEqual(json.loads(rc["result"]["content"][0]["text"]), rc["result"]["structuredContent"])

                cf = _mcp_call(base, 8, "tools/call", {"name": "wiki_write", "arguments": {"path": "notes/demo-a.md", "content": note, "expected_sha256": "0" * 64}})
                self.assertTrue(cf["result"]["isError"])
                self.assertEqual(cf["result"]["structuredContent"]["error_code"], "cas_conflict")

                bad_sc = _mcp_call(base, 9, "tools/call", {"name": "memory_save", "arguments": {"scope": "bad-scope", "text": "hello", "dry_run": True}})
                self.assertTrue(bad_sc["result"]["isError"])
                self.assertEqual(bad_sc["result"]["structuredContent"]["error_code"], "invalid_scope")

                fake_tok = "ghp_" + ("A" * 36)
                bad_sec = _mcp_call(base, 10, "tools/call", {"name": "memory_save", "arguments": {"scope": "global", "text": f"token {fake_tok}", "dry_run": True}})
                self.assertTrue(bad_sec["result"]["isError"])
                self.assertEqual(bad_sec["result"]["structuredContent"]["error_code"], "secret_detected")

                st_bad, _, raw_bad = _http_req(f"{base}/api/search?q=demo&rebuild=true")
                self.assertEqual(st_bad, 400)
                self.assertEqual(json.loads(raw_bad)["error_code"], "invalid_request")
            finally:
                _stop_server(proc)

    def test_query_vector_lru_circuit_breaker_and_fallback_telemetry(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kura-v053-lru-") as td, _ControllableEmbedServer() as srv:
            root = Path(td) / "wiki"
            env = {**os.environ, "KURA_EMBED_URL": srv.url}
            self.assertEqual(run_cmd([str(self.bin), "init", "--root", str(root), "--title", "LRU Test"]).returncode, 0)
            note_file = Path(td) / "n.md"
            note_file.write_text(make_note_md("nvme-doc", "NVMe Persistence", "NVMe storage durability.\n"), encoding="utf-8")
            self.assertEqual(run_cmd([str(self.bin), "--local", "write", "notes/nvme-doc.md", "--file", str(note_file), "--root", str(root)]).returncode, 0)
            self.assertEqual(run_cmd([str(self.bin), "--local", "memory", "save", "--root", str(root), "--scope", "global", "--text", "Mesh routing uses overlay tables"]).returncode, 0)
            sync_r = run_cmd([str(self.bin), "embed", "sync", "--root", str(root), "--json"], env=env)
            self.assertEqual(sync_r.returncode, 0, sync_r.stderr + sync_r.stdout)

            proc, base = _spawn_server([str(self.bin), "serve", "--root", str(root), "--host", "127.0.0.1", "--port", "0"], env=env)
            try:
                srv.calls.clear()
                _mcp_call(base, 1, "tools/call", {"name": "kura_recall", "arguments": {"query": "nvme persistence"}})
                _mcp_call(base, 2, "tools/call", {"name": "kura_recall", "arguments": {"query": "nvme persistence"}})
                _mcp_call(base, 3, "tools/call", {"name": "kura_recall", "arguments": {"query": "  NVME Persistence  "}})
                self.assertEqual(len(srv.calls), 1, f"expected 1 embed call due to qvec LRU, got {srv.calls}")

                srv.fail_mode = True
                fb1 = _mcp_call(base, 4, "tools/call", {"name": "kura_recall", "arguments": {"query": "mesh routing alpha"}})
                self.assertIn("embedding fallback", " ".join(fb1["result"]["structuredContent"].get("warnings", [])))
                self.assertEqual(len(srv.calls), 2)

                fb2 = _mcp_call(base, 5, "tools/call", {"name": "kura_recall", "arguments": {"query": "mesh routing beta"}})
                self.assertIn("embedding circuit open", " ".join(fb2["result"]["structuredContent"].get("warnings", [])))
                self.assertEqual(len(srv.calls), 2, "circuit breaker should prevent second failing HTTP embed call")

                st_code, _, st_raw = _http_req(f"{base}/api/stats?days=7")
                self.assertEqual(st_code, 200)
                stats = json.loads(st_raw)
                self.assertGreaterEqual(stats.get("embed_fallbacks", 0), 2)
                self.assertIsInstance(stats.get("top_error_codes"), list)
            finally:
                _stop_server(proc)

    def test_zero_hit_project_scope_hint_and_atomic_embed_space_swap(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kura-v053-swap-") as td, _ControllableEmbedServer() as srv:
            root = Path(td) / "wiki"
            self.assertEqual(run_cmd([str(self.bin), "init", "--root", str(root), "--title", "Swap Test"]).returncode, 0)
            note_file = Path(td) / "c.md"
            note_file.write_text(make_note_md("doc-c", "Doc C", "Concord storage notes.\n"), encoding="utf-8")
            self.assertEqual(run_cmd([str(self.bin), "--local", "write", "notes/doc-c.md", "--file", str(note_file), "--root", str(root)]).returncode, 0)
            self.assertEqual(run_cmd([str(self.bin), "--local", "memory", "save", "--root", str(root), "--scope", "project:github.com/acme/concord-blood", "--text", "Concord blood transport uses ws_recv_data"]).returncode, 0)

            env_a = {**os.environ, "KURA_EMBED_URL": srv.url, "KURA_EMBED_MODEL": "model-a"}
            r_a = run_cmd([str(self.bin), "embed", "sync", "--root", str(root), "--json"], env=env_a)
            self.assertEqual(r_a.returncode, 0, r_a.stderr + r_a.stdout)
            key_a, cnt_a = _read_vec_meta(root)
            self.assertTrue(key_a.startswith("sha256:"))
            self.assertEqual(cnt_a, 2)

            srv.fail_mode = True
            env_b = {**os.environ, "KURA_EMBED_URL": srv.url, "KURA_EMBED_MODEL": "model-b"}
            r_b_fail = run_cmd([str(self.bin), "embed", "sync", "--root", str(root), "--json"], env=env_b)
            self.assertNotEqual(r_b_fail.returncode, 0)
            key_after_fail, cnt_after_fail = _read_vec_meta(root)
            self.assertEqual(key_after_fail, key_a)
            self.assertEqual(cnt_after_fail, cnt_a)

            srv.fail_mode = False
            r_b_ok = run_cmd([str(self.bin), "embed", "sync", "--root", str(root), "--json"], env=env_b)
            self.assertEqual(r_b_ok.returncode, 0, r_b_ok.stderr + r_b_ok.stdout)
            key_b, cnt_b = _read_vec_meta(root)
            self.assertNotEqual(key_b, key_a)
            self.assertEqual(cnt_b, 2)

            proc, base = _spawn_server([str(self.bin), "serve", "--root", str(root), "--host", "127.0.0.1", "--port", "0"], env=env_b)
            try:
                zh = _mcp_call(base, 1, "tools/call", {"name": "memory_search", "arguments": {"query": "concord-blood zzznomatch"}})
                zh_sc = zh["result"]["structuredContent"]
                self.assertEqual(len(zh_sc["results"]), 0)
                self.assertIn("project:github.com/acme/concord-blood", " ".join(zh_sc.get("warnings", [])))

                hit = _mcp_call(base, 2, "tools/call", {"name": "memory_search", "arguments": {"query": "concord-blood", "project": "github.com/acme/concord-blood"}})
                self.assertEqual(len(hit["result"]["structuredContent"]["results"]), 1)
            finally:
                _stop_server(proc)

    def test_delta_overlay_df_idf_parity_over_live_http(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kura-v053-delta-") as td:
            root = Path(td) / "wiki"
            self.assertEqual(run_cmd([str(self.bin), "init", "--root", str(root), "--title", "Delta IDF"]).returncode, 0)
            for doc_id, body in (("note-a", "cobalt\n"), ("note-b", "cobalt\n"), ("note-z", "quartz\n")):
                nf = Path(td) / f"{doc_id}.md"
                nf.write_text(make_note_md(doc_id, doc_id.replace("-", " ").title(), body), encoding="utf-8")
                self.assertEqual(run_cmd([str(self.bin), "--local", "write", f"notes/{doc_id}.md", "--file", str(nf), "--root", str(root)]).returncode, 0)

            proc, base = _spawn_server([str(self.bin), "serve", "--root", str(root), "--host", "127.0.0.1", "--port", "0"])
            try:
                st0, _, _ = _http_req(f"{base}/api/search?q=cobalt+quartz&mode=recall")
                self.assertEqual(st0, 200)

                rd = _mcp_call(base, 1, "tools/call", {"name": "wiki_read", "arguments": {"target": "note-a"}})
                sha_a = rd["result"]["structuredContent"]["sha256"]
                updated = make_note_md("note-a", "Note A", "quartz\n")
                wr_body = json.dumps({"path": "notes/note-a.md", "content": updated, "expected_sha256": sha_a}).encode("utf-8")
                st_w, _, raw_w = _http_req(f"{base}/api/write", method="POST", body=wr_body, headers={"Content-Type": "application/json"})
                self.assertEqual(st_w, 200, raw_w)

                st_h, _, raw_h = _http_req(f"{base}/api/search?q=cobalt+quartz&mode=recall")
                self.assertEqual(st_h, 200, raw_h)
                warm_ids = [r["id"] for r in json.loads(raw_h)["results"]]
                self.assertEqual(warm_ids[0], "note-b")

                cold = run_cmd([str(self.bin), "--local", "search", "cobalt quartz", "--root", str(root), "--mode", "recall", "--json"])
                self.assertEqual(cold.returncode, 0, cold.stderr)
                cold_ids = [r["id"] for r in json.loads(cold.stdout)["results"]]
                self.assertEqual(warm_ids, cold_ids)
            finally:
                _stop_server(proc)


if __name__ == "__main__":
    unittest.main()
