#!/usr/bin/env python3
"""E2E tests for POST /api/search (vector, base64 f32, hybrid RRF, validation) and live delta writes."""

from __future__ import annotations

import base64
import hashlib
import json
import sqlite3
import struct
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from bench.common import KuraServer  # noqa: E402
from tests.e2e_helpers import resolve_kura_bin, run_cmd  # noqa: E402


def _b64_f32(vals: list[float]) -> str:
    return base64.b64encode(struct.pack(f"<{len(vals)}f", *vals)).decode("ascii")


def _quantize_i8_bytes(vals: list[float]) -> bytes:
    norm = sum(x * x for x in vals) ** 0.5 or 1.0
    out = bytearray()
    for x in vals:
        q = int(round(max(-1.0, min(1.0, x / norm)) * 127.0))
        q = max(-127, min(127, q))
        out.append(q & 0xFF)
    return bytes(out)


def _http_json(url: str, method: str = "GET", payload: dict | None = None) -> tuple[int, dict]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        raw = err.read().decode("utf-8", errors="replace")
        try:
            return err.code, json.loads(raw)
        except json.JSONDecodeError:
            return err.code, {"raw": raw}


def _seed_vec_db(root: Path, doc_vecs: dict[str, list[float]]) -> None:
    kdb = root / ".cache" / "kura.sqlite"
    vdb = root / ".cache" / "kura-vectors.sqlite"
    kconn = sqlite3.connect(str(kdb))
    rows = kconn.execute("SELECT doc_id, title, body_verified, body_unverified FROM docs").fetchall()
    kconn.close()
    sha_map = {}
    for did, title, bv, bu in rows:
        body = bv if (bv and bv.strip()) else bu
        text = f"{title}\n{body}" if (body and body.strip()) else title
        sha_map[did] = hashlib.sha256(text.encode("utf-8")).hexdigest()

    vconn = sqlite3.connect(str(vdb))
    vconn.execute("PRAGMA journal_mode=WAL")
    vconn.execute(
        "CREATE TABLE IF NOT EXISTS vec_items ("
        "kind TEXT NOT NULL, item_id TEXT NOT NULL, content_sha TEXT NOT NULL, "
        "dim INTEGER NOT NULL, qvec BLOB NOT NULL, PRIMARY KEY(kind, item_id))"
    )
    vconn.execute("CREATE TABLE IF NOT EXISTS vec_meta (key TEXT PRIMARY KEY, val TEXT NOT NULL)")
    vconn.execute("INSERT OR REPLACE INTO vec_meta(key, val) VALUES ('space_key', 'sha256:e2e_test_32')")
    vconn.execute("INSERT OR REPLACE INTO vec_meta(key, val) VALUES ('dim', '32')")
    for did, vec in doc_vecs.items():
        vconn.execute(
            "INSERT OR REPLACE INTO vec_items(kind, item_id, content_sha, dim, qvec) VALUES (?, ?, ?, ?, ?)",
            ("doc", did, sha_map[did], len(vec), _quantize_i8_bytes(vec)),
        )
    vconn.commit()
    vconn.close()


class TestPostSearchAndDeltaOverlay(unittest.TestCase):
    def test_post_search_vector_b64_hybrid_validation_and_live_delta_write(self) -> None:
        kura_bin = resolve_kura_bin()
        with tempfile.TemporaryDirectory(prefix="kura-e2e-post-") as tmp:
            root = Path(tmp) / "wiki"
            r_init = run_cmd([str(kura_bin), "init", "--root", str(root), "--title", "PostSearch"])
            self.assertEqual(r_init.returncode, 0, r_init.stderr)

            notes = {
                "alpha-doc": (
                    "---\nid: alpha-doc\ntitle: Alpha Consensus\nkind: note\ndomain: notes\n"
                    "status: active\nconfidence: high\nupdated: 2026-12-26\ntags: [consensus]\n---\n\n"
                    "Initial alphaoldmarker consensus notes.\n"
                ),
                "beta-doc": (
                    "---\nid: beta-doc\ntitle: Beta Networking\nkind: note\ndomain: notes\n"
                    "status: active\nconfidence: high\nupdated: 2026-12-26\ntags: [network]\n---\n\n"
                    "Socket multiplexing and epoll event loops.\n"
                ),
            }
            for did, md in notes.items():
                (root / "notes" / f"{did}.md").write_text(md, encoding="utf-8")

            r_sync = run_cmd([str(kura_bin), "sync-index", "--root", str(root), "--rebuild", "--sync-index", "--json"])
            self.assertEqual(r_sync.returncode, 0, r_sync.stderr)

            v_alpha = [1.0 if i < 8 else 0.0 for i in range(32)]
            v_beta = [1.0 if 16 <= i < 24 else 0.0 for i in range(32)]
            _seed_vec_db(root, {"alpha-doc": v_alpha, "beta-doc": v_beta})

            with KuraServer(kura_bin, root, timeout=30.0) as srv:
                base_url = f"http://{srv.host}:{srv.port}"

                # 1. Pure vector search via JSON float array (query_vec)
                st, body = _http_json(
                    f"{base_url}/api/search",
                    method="POST",
                    payload={"query": "", "query_vec": v_beta, "top": 2, "min_score": 0.0},
                )
                self.assertEqual(st, 200, body)
                self.assertEqual(body["results"][0]["id"], "beta-doc")
                self.assertIn("vec-cos", body["results"][0]["reasons"])

                # 2. Pure vector search via little-endian float32 base64
                st, body = _http_json(
                    f"{base_url}/api/search",
                    method="POST",
                    payload={"query": "", "query_vec_f32_b64": _b64_f32(v_alpha), "top": 2, "min_score": 0.0},
                )
                self.assertEqual(st, 200, body)
                self.assertEqual(body["results"][0]["id"], "alpha-doc")

                # 3. Hybrid RRF search combines lexical + vector
                st, body = _http_json(
                    f"{base_url}/api/search",
                    method="POST",
                    payload={"query": "epoll sockets", "query_vec_f32_b64": _b64_f32(v_beta), "top": 2, "min_score": 0.0},
                )
                self.assertEqual(st, 200, body)
                self.assertEqual(body["results"][0]["id"], "beta-doc")
                self.assertIn("vec-rrf", body["results"][0]["reasons"])

                # 4. Invalid base64 and non-multiple-of-4 bytes return HTTP 400
                st_bad1, _ = _http_json(
                    f"{base_url}/api/search",
                    method="POST",
                    payload={"query": "", "query_vec_f32_b64": "!!!not-base64!!!"},
                )
                self.assertEqual(st_bad1, 400)
                st_bad2, _ = _http_json(
                    f"{base_url}/api/search",
                    method="POST",
                    payload={"query": "", "query_vec_f32_b64": base64.b64encode(b"abc").decode("ascii")},
                )
                self.assertEqual(st_bad2, 400)

                # 5. Live POST /api/write updates L2DeltaOverlay immediately with zero restart
                st_pg, pg = _http_json(f"{base_url}/api/page?target=alpha-doc")
                self.assertEqual(st_pg, 200, pg)
                updated_md = (
                    "---\nid: alpha-doc\ntitle: Alpha Consensus Revised\nkind: note\ndomain: notes\n"
                    "status: active\nconfidence: high\nupdated: 2026-12-26\ntags: [consensus]\n---\n\n"
                    "Updated alphanewmarker consensus notes.\n"
                )
                st_wr, wr = _http_json(
                    f"{base_url}/api/write",
                    method="POST",
                    payload={
                        "path": "notes/alpha-doc.md",
                        "content": updated_md,
                        "expected_sha256": pg["sha256"],
                        "sync_index": True,
                    },
                )
                self.assertEqual(st_wr, 200, wr)

                st_new, b_new = _http_json(
                    f"{base_url}/api/search",
                    method="POST",
                    payload={"query": "alphanewmarker", "top": 5, "min_score": 0.0, "mode": "recall"},
                )
                self.assertEqual(st_new, 200, b_new)
                self.assertEqual([h["id"] for h in b_new["results"]], ["alpha-doc"])

                st_old, b_old = _http_json(
                    f"{base_url}/api/search",
                    method="POST",
                    payload={"query": "alphaoldmarker", "top": 5, "min_score": 0.0, "mode": "recall"},
                )
                self.assertEqual(st_old, 200, b_old)
                self.assertEqual(b_old["results"], [])

            # 6. Verify durability on disk via a fresh CLI invocation
            r_cli = run_cmd([str(kura_bin), "search", "alphanewmarker", "--root", str(root), "--mode", "recall", "--json"])
            self.assertEqual(r_cli.returncode, 0, r_cli.stderr)
            cli_data = json.loads(r_cli.stdout)
            self.assertEqual([h["id"] for h in cli_data["results"]], ["alpha-doc"])


if __name__ == "__main__":
    unittest.main()
