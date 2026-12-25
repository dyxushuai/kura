#!/usr/bin/env python3
"""End-to-end tests for KURA_EMBED_URL local vector hybrid retrieval, sync, scoping, and abstention."""

from __future__ import annotations

import hashlib
import http.server
import json
import math
import os
import queue
import signal
import socket
import sqlite3
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from e2e_helpers import (
    TODAY,
    make_note_md,
    resolve_kura_bin,
    seed_synthetic_wiki,
)


def _run_cmd(args: list[str], env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(args, capture_output=True, text=True, check=False, env=env)


def _norm(vec: list[float]) -> list[float]:
    s = math.sqrt(sum(x * x for x in vec))
    return [x / s for x in vec] if s > 0.0 else vec


def _semantic_vec(text: str) -> list[float]:
    low = text.lower()
    if any(k in low for k in ("nvme", "storage", "disk", "persistence", "shard")):
        return _norm([1.0, 0.1, 0.0, 0.0])
    if "korean" in low and "phrase" in low:
        return _norm([0.58, 0.0, 0.0, 0.81])  # ~0.58 cosine to NVMe distractor (< 0.65)
    if any(k in low for k in ("mesh", "routing", "packet", "forwarding", "overlay")):
        return _norm([0.0, 1.0, 0.1, 0.0])
    if any(k in low for k in ("garden", "tomato", "botany", "soil")):
        return _norm([0.0, 0.0, 1.0, 0.0])
    return _norm([0.0, 0.0, 0.0, 1.0])


class _MockEmbedServer:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []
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
                resp = json.dumps({"embeddings": [_semantic_vec(t) for t in texts]}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(resp)))
                self.end_headers()
                self.wfile.write(resp)

        self._srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = int(self._srv.server_address[1])
        self.url = f"http://127.0.0.1:{self.port}/embed"
        self._thread = threading.Thread(target=self._srv.serve_forever, daemon=True)

    def __enter__(self) -> _MockEmbedServer:
        self._thread.start()
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self._srv.shutdown()
        self._srv.server_close()


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _spawn_serve(kura_bin: Path, root: Path, env: dict[str, str]) -> tuple[subprocess.Popen[str], str]:
    port = _free_port()
    proc = subprocess.Popen(
        [str(kura_bin), "serve", "--root", str(root), "--host", "127.0.0.1", "--port", str(port)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    base = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise AssertionError(f"kura serve exited early: {proc.stderr.read() if proc.stderr else ''}")
        try:
            with urllib.request.urlopen(f"{base}/health", timeout=0.5) as resp:
                if resp.status == 200:
                    return proc, base
        except Exception:
            time.sleep(0.05)
    proc.kill()
    raise AssertionError("timed out waiting for kura serve")


def _http_json(url: str, method: str = "GET", payload: dict | None = None, headers: dict | None = None) -> tuple[int, dict]:
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            return int(resp.status), json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return int(e.code), json.loads(e.read().decode("utf-8"))


class TestKuraHybridVectorRetrieval(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.kura_bin = resolve_kura_bin()

    def test_hybrid_sync_paraphrase_scoping_lifecycle_and_abstention(self) -> None:
        with _MockEmbedServer() as embed, tempfile.TemporaryDirectory(prefix="kura-e2e-hyb-") as td:
            root = seed_synthetic_wiki(Path(td) / "wiki")
            env_no_vec = {k: v for k, v in os.environ.items() if k != "KURA_EMBED_URL"}
            env_vec = dict(env_no_vec)
            env_vec["KURA_EMBED_URL"] = embed.url

            # Seed L2 domain pages (one active mesh page, one deprecated mesh page).
            (root / "systems" / "mesh-net.md").write_text(
                "---\nid: mesh-net\ntitle: Overlay Fabric\nkind: note\ndomain: systems\nstatus: active\nconfidence: high\nupdated: 2026-12-25\ntags: [mesh]\n---\n\nOverlay mesh topology.\n",
                encoding="utf-8",
            )
            (root / "systems" / "old-mesh.md").write_text(
                "---\nid: old-mesh\ntitle: Old Mesh Relay\nkind: note\ndomain: systems\nstatus: superseded\nsuperseded_by: mesh-net\nconfidence: high\nupdated: 2026-12-25\ntags: [mesh]\n---\n\nSuperseded mesh relay.\n",
                encoding="utf-8",
            )

            # Seed L1 memories across projects + global archived memory.
            m_alpha = json.loads(_run_cmd([
                str(self.kura_bin), "memory", "save", "--root", str(root),
                "--scope", "project:github.com/acme/alpha", "--kind", "fact", "--force", "--json",
                "--text", "Aurora keeps NVMe shard replicas on local drives.",
            ], env=env_no_vec).stdout)
            m_beta = json.loads(_run_cmd([
                str(self.kura_bin), "memory", "save", "--root", str(root),
                "--scope", "project:github.com/acme/beta", "--kind", "fact", "--force", "--json",
                "--text", "Beta storage engine mounts NVMe storage disks.",
            ], env=env_no_vec).stdout)
            m_arch = json.loads(_run_cmd([
                str(self.kura_bin), "memory", "save", "--root", str(root),
                "--scope", "global", "--kind", "fact", "--force", "--json",
                "--text", "Archived NVMe storage shard note.",
            ], env=env_no_vec).stdout)
            self.assertEqual(_run_cmd([str(self.kura_bin), "memory", "forget", m_arch["id"], "--root", str(root)], env=env_no_vec).returncode, 0)

            # 1. Without KURA_EMBED_URL: zero calls to embedder, pure lexical abstains on zero-overlap paraphrase.
            no_vec_res = json.loads(_run_cmd([
                str(self.kura_bin), "memory", "search", "disk persistence tier",
                "--root", str(root), "--project", "github.com/acme/alpha", "--json",
            ], env=env_no_vec).stdout)
            self.assertEqual(no_vec_res["results"], [])
            self.assertEqual(len(embed.calls), 0)

            # 2. CLI `kura embed sync` batches missing items into .cache/kura-vectors.sqlite.
            sync_out = json.loads(_run_cmd([str(self.kura_bin), "embed", "sync", "--root", str(root), "--json"], env=env_vec).stdout)
            self.assertTrue(sync_out["ok"])
            self.assertGreaterEqual(sync_out["mem_synced"], 2)
            self.assertGreaterEqual(sync_out["doc_synced"], 4)
            self.assertTrue((root / ".cache" / "kura-vectors.sqlite").exists())

            # 3. CLI hybrid search finds zero-overlap paraphrase, never leaks beta or archived.
            cli_mem = json.loads(_run_cmd([
                str(self.kura_bin), "memory", "search", "disk persistence tier",
                "--root", str(root), "--project", "github.com/acme/alpha", "--json",
            ], env=env_vec).stdout)
            self.assertEqual([h["id"] for h in cli_mem["results"]], [m_alpha["id"]])

            # 4. Serve HTTP/MCP tests with KURA_EMBED_URL set.
            proc, base = _spawn_serve(self.kura_bin, root, env_vec)
            try:
                # L1 semantic paraphrase via REST.
                st, r_mem = _http_json(f"{base}/api/memory/search", method="POST", payload={
                    "query": "disk persistence tier", "project": "github.com/acme/alpha", "top": 5, "min_score": 0.5,
                })
                self.assertEqual(st, 200)
                self.assertEqual([h["id"] for h in r_mem["results"]], [m_alpha["id"]])
                self.assertNotIn(m_beta["id"], [h["id"] for h in r_mem["results"]])
                self.assertNotIn(m_arch["id"], [h["id"] for h in r_mem["results"]])

                # L1 unrelated topic & topical distractor (cos < 0.56) cleanly abstain.
                st, r_abs = _http_json(f"{base}/api/memory/search", method="POST", payload={
                    "query": "organic tomato soil botany", "project": "github.com/acme/alpha", "top": 5, "min_score": 0.5,
                })
                self.assertEqual(st, 200)
                self.assertEqual(r_abs["results"], [])
                st, r_dist = _http_json(f"{base}/api/memory/search", method="POST", payload={
                    "query": "korean phrases travel", "project": "github.com/acme/alpha", "top": 5, "min_score": 0.5,
                })
                self.assertEqual(st, 200)
                self.assertEqual(r_dist["results"], [])

                # L2 wiki semantic paraphrase + active_only excludes deprecated old-mesh.
                st, r_doc = _http_json(f"{base}/api/search?q=packet+forwarding&domain=systems&active_only=true&top=5&min_score=0.5")
                self.assertEqual(st, 200)
                self.assertEqual([h["id"] for h in r_doc["results"]], ["mesh-net"])
                self.assertIn("vec-rrf", r_doc["results"][0]["reasons"])

                # Auto-embed on POST /api/memory/save + immediate visibility in /api/recall and /mcp.
                st, saved_new = _http_json(f"{base}/api/memory/save", method="POST", payload={
                    "scope": "global", "kind": "rule", "force": True,
                    "text": "Fresh NVMe storage policy written over HTTP.",
                })
                self.assertEqual(st, 200)

                st, r_rec = _http_json(f"{base}/api/recall", method="POST", payload={
                    "query": "disk persistence tier", "project": "github.com/acme/alpha",
                })
                self.assertEqual(st, 200)
                rec_ids = [h["id"] for h in r_rec["memories"]]
                self.assertIn(saved_new["id"], rec_ids)
                self.assertIn(m_alpha["id"], rec_ids)

                # MCP tool call with cache + hybrid search.
                st, r_mcp = _http_json(f"{base}/mcp", method="POST", payload={
                    "jsonrpc": "2.0", "id": 7, "method": "tools/call",
                    "params": {"name": "wiki_search", "arguments": {"query": "packet forwarding", "domain": "systems", "active_only": True}},
                }, headers={"Accept": "application/json"})
                self.assertEqual(st, 200)
                mcp_payload = json.loads(r_mcp["result"]["content"][0]["text"])
                self.assertEqual([h["id"] for h in mcp_payload["results"]], ["mesh-net"])

                # POST /api/embed/sync endpoint returns ok=true.
                st, r_sync = _http_json(f"{base}/api/embed/sync", method="POST", payload={"kind": "all"})
                self.assertEqual(st, 200)
                self.assertTrue(r_sync["ok"])
            finally:
                proc.send_signal(signal.SIGTERM)
                self.assertEqual(proc.wait(timeout=5.0), 0)

    def test_write_time_embed_hooks_vector_gc_and_stdio_mcp_hybrid(self) -> None:
        def _vec_ids(root: Path, kind: str) -> set[str]:
            db_path = root / ".cache" / "kura-vectors.sqlite"
            if not db_path.exists():
                return set()
            with sqlite3.connect(str(db_path)) as conn:
                rows = conn.execute("SELECT item_id FROM vec_items WHERE kind = ?", (kind,)).fetchall()
            return {str(r[0]) for r in rows}

        def _spawn_mcp(root: Path, env: dict[str, str]) -> tuple[subprocess.Popen[str], queue.Queue[str | None]]:
            proc = subprocess.Popen(
                [str(self.kura_bin), "mcp", "--root", str(root)],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", bufsize=1, env=env,
            )
            q: queue.Queue[str | None] = queue.Queue()
            def _pump() -> None:
                assert proc.stdout is not None
                for ln in proc.stdout:
                    q.put(ln)
                q.put(None)
            threading.Thread(target=_pump, daemon=True).start()
            return proc, q

        def _mcp_req(proc: subprocess.Popen[str], q: queue.Queue[str | None], rid: int, method: str, params: dict) -> dict:
            assert proc.stdin is not None
            proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": rid, "method": method, "params": params}) + "\n")
            proc.stdin.flush()
            ln = q.get(timeout=10.0)
            assert ln is not None
            return json.loads(ln)

        with _MockEmbedServer() as embed, tempfile.TemporaryDirectory(prefix="kura-e2e-hyb-hooks-") as td:
            root = seed_synthetic_wiki(Path(td) / "wiki")
            env_vec = {**os.environ, "KURA_EMBED_URL": embed.url, "KURA_NO_TELEMETRY": "1"}

            # 1. CLI write-time hooks: dry-run & non-domain index/log skip embedding; domain write, memory save, memory promote embed.
            note_p = Path(td) / "cli_note.md"
            note_p.write_text(make_note_md("cli-mesh", "CLI Mesh", "Overlay mesh topology.\n", tags=["mesh"]), encoding="utf-8")
            self.assertEqual(_run_cmd([str(self.kura_bin), "write", "notes/cli-mesh.md", "--file", str(note_p), "--dry-run", "--root", str(root)], env=env_vec).returncode, 0)
            self.assertEqual(len(embed.calls), 0)
            self.assertEqual(_run_cmd([str(self.kura_bin), "write", "notes/cli-mesh.md", "--file", str(note_p), "--root", str(root)], env=env_vec).returncode, 0)
            self.assertIn("cli-mesh", _vec_ids(root, "doc"))

            log_p = Path(td) / "log.md"
            log_p.write_text(f"# Wiki operation log\n\n## [{TODAY}] ingest | test\n\n- entry\n", encoding="utf-8")
            log_sha = hashlib.sha256((root / "log.md").read_bytes()).hexdigest()
            calls_before = len(embed.calls)
            self.assertEqual(_run_cmd([str(self.kura_bin), "write", "log.md", "--file", str(log_p), "--expected-sha256", log_sha, "--root", str(root)], env=env_vec).returncode, 0)
            self.assertEqual(len(embed.calls), calls_before)
            self.assertNotIn("log", _vec_ids(root, "doc"))

            m_cli = json.loads(_run_cmd([
                str(self.kura_bin), "memory", "save", "--root", str(root),
                "--scope", "global", "--kind", "fact", "--force", "--json",
                "--text", "CLI NVMe shard layout rule.",
            ], env=env_vec).stdout)
            self.assertIn(m_cli["id"], _vec_ids(root, "mem"))

            prom_p = Path(td) / "prom_cli.md"
            prom_p.write_text(make_note_md("cli-promoted", "CLI Promoted", "Mesh overlay guide.\n", tags=["mesh"]), encoding="utf-8")
            r_prom = _run_cmd([
                str(self.kura_bin), "memory", "promote", "--root", str(root),
                "--id", m_cli["id"], "--wiki-path", "notes/cli-promoted.md",
                "--file", str(prom_p), "--summary", "Promoted NVMe and mesh guide.", "--json",
            ], env=env_vec)
            self.assertEqual(r_prom.returncode, 0, r_prom.stderr)
            self.assertIn("cli-promoted", _vec_ids(root, "doc"))
            self.assertIn(m_cli["id"], _vec_ids(root, "mem"))

            hub_p = Path(td) / "hub.md"
            hub_p.write_text(make_note_md("graph-hub", "Graph Hub", "Links [cli-promoted](cli-promoted.md).\n", tags=["hub"]), encoding="utf-8")
            self.assertEqual(_run_cmd([str(self.kura_bin), "write", "notes/graph-hub.md", "--file", str(hub_p), "--root", str(root)], env=env_vec).returncode, 0)
            (root / "notes/cli-promoted.md").write_text(
                make_note_md("cli-promoted", "CLI Promoted", "Mesh overlay guide linking [graph-hub](graph-hub.md).\n", tags=["mesh"]),
                encoding="utf-8",
            )

            # 2. memory_forget immediately deletes vector; maintain & embed sync GC orphaned doc vectors.
            self.assertEqual(_run_cmd([str(self.kura_bin), "memory", "forget", m_cli["id"], "--root", str(root)], env=env_vec).returncode, 0)
            self.assertNotIn(m_cli["id"], _vec_ids(root, "mem"))

            (root / "notes/cli-mesh.md").unlink()
            idx_txt = "\n".join(ln for ln in (root / "index.md").read_text(encoding="utf-8").splitlines() if "notes/cli-mesh.md" not in ln) + "\n"
            (root / "index.md").write_text(idx_txt, encoding="utf-8")
            self.assertIn("cli-mesh", _vec_ids(root, "doc"))
            mnt_r = _run_cmd([str(self.kura_bin), "maintain", "--root", str(root), "--json"], env=env_vec)
            self.assertEqual(mnt_r.returncode, 0, mnt_r.stderr + mnt_r.stdout)
            self.assertNotIn("cli-mesh", _vec_ids(root, "doc"))

            # 3. Stdio MCP session: dry_run skips embed, real mutations embed, and stdio hybrid search works.
            proc, q = _spawn_mcp(root, env_vec)
            try:
                assert proc.stdin is not None
                _mcp_req(proc, q, 1, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {}})
                proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
                proc.stdin.flush()

                c0 = len(embed.calls)
                _mcp_req(proc, q, 2, "tools/call", {"name": "wiki_write", "arguments": {
                    "path": "notes/mcp-dry.md", "content": make_note_md("mcp-dry", "MCP Dry", "Overlay mesh.\n"), "dry_run": True,
                }})
                _mcp_req(proc, q, 3, "tools/call", {"name": "memory_save", "arguments": {
                    "scope": "global", "kind": "fact", "text": "Dry NVMe memory.", "dry_run": True,
                }})
                self.assertEqual(len(embed.calls), c0)

                _mcp_req(proc, q, 4, "tools/call", {"name": "wiki_write", "arguments": {
                    "path": "notes/mcp-mesh.md", "content": make_note_md("mcp-mesh", "MCP Mesh", "Overlay mesh routing.\n", tags=["mesh"]),
                }})
                self.assertIn("mcp-mesh", _vec_ids(root, "doc"))

                r_ms = _mcp_req(proc, q, 5, "tools/call", {"name": "memory_save", "arguments": {
                    "scope": "global", "kind": "fact", "force": True, "text": "Stdio MCP keeps NVMe shard replicas.",
                }})
                mcp_mid = json.loads(r_ms["result"]["content"][0]["text"])["id"]
                self.assertIn(mcp_mid, _vec_ids(root, "mem"))

                r_mp = _mcp_req(proc, q, 6, "tools/call", {"name": "memory_promote", "arguments": {
                    "memory_id": mcp_mid, "wiki_path": "notes/mcp-promoted.md",
                    "wiki_content": make_note_md("mcp-promoted", "MCP Promoted", "Mesh routing promoted.\n", tags=["mesh"]),
                    "pointer_summary": "NVMe shard pointer promoted.", "dry_run": True,
                }})
                self.assertFalse(_vec_ids(root, "doc").__contains__("mcp-promoted"))

                _mcp_req(proc, q, 7, "tools/call", {"name": "memory_promote", "arguments": {
                    "memory_id": mcp_mid, "wiki_path": "notes/mcp-promoted.md",
                    "wiki_content": make_note_md("mcp-promoted", "MCP Promoted", "Mesh routing promoted.\n", tags=["mesh"]),
                    "pointer_summary": "NVMe shard pointer promoted.",
                }})
                self.assertIn("mcp-promoted", _vec_ids(root, "doc"))
                self.assertIn(mcp_mid, _vec_ids(root, "mem"))

                # Hybrid vector search over stdio MCP (zero lexical overlap).
                r_ws = _mcp_req(proc, q, 8, "tools/call", {"name": "wiki_search", "arguments": {
                    "query": "packet forwarding", "domain": "notes", "active_only": True,
                }})
                ws_pay = json.loads(r_ws["result"]["content"][0]["text"])
                ws_ids = [h["id"] for h in ws_pay["results"]]
                self.assertIn("mcp-mesh", ws_ids)
                self.assertIn("vec-rrf", ws_pay["results"][0]["reasons"])

                r_ms_q = _mcp_req(proc, q, 9, "tools/call", {"name": "memory_search", "arguments": {
                    "query": "disk persistence tier", "top": 5,
                }})
                ms_pay = json.loads(r_ms_q["result"]["content"][0]["text"])
                self.assertIn(mcp_mid, [h["id"] for h in ms_pay["results"]])

                r_rec = _mcp_req(proc, q, 10, "tools/call", {"name": "kura_recall", "arguments": {
                    "query": "disk persistence tier", "budget_bytes": 4096,
                }})
                rec_pay = json.loads(r_rec["result"]["content"][0]["text"])
                self.assertIn(mcp_mid, [h["id"] for h in rec_pay["memories"]])
            finally:
                if proc.stdin:
                    proc.stdin.close()
                self.assertEqual(proc.wait(timeout=5.0), 0)

            (root / "notes/mcp-mesh.md").unlink()
            self.assertIn("mcp-mesh", _vec_ids(root, "doc"))
            es = _run_cmd([str(self.kura_bin), "embed", "sync", "--root", str(root), "--json"], env=env_vec)
            self.assertEqual(es.returncode, 0, es.stderr)
            self.assertNotIn("mcp-mesh", _vec_ids(root, "doc"))


if __name__ == "__main__":
    unittest.main()
