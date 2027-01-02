"""Security, robustness, and CLI contract regression E2E tests for kura."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from e2e_helpers import (
    McpHttpClient,
    REPO_ROOT,
    TODAY,
    YESTERDAY,
    make_note_md,
    resolve_kura_bin,
    run_cmd,
    seed_synthetic_wiki,
)


class KuraSecurityE2ETests(unittest.TestCase):
    def setUp(self) -> None:
        self.bin = resolve_kura_bin()

    def test_v1_cjk_boundaries_do_not_panic(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kura-cjk-") as td:
            root = seed_synthetic_wiki(Path(td) / "w")
            (root / "log.md").write_text("# Log\n\n## [2026年12月25日] lint | cjk\n\n- ok\n", encoding="utf-8")
            (root / "sources" / f"{YESTERDAY}-sample" / "MANIFEST.sha256").write_text(
                "中文标题测试行超过六十七个字节中文标题测试行超过六十七个字节中文\n",
                encoding="utf-8",
            )
            res = run_cmd([str(self.bin), "validate", "--root", str(root), "--json"])
            self.assertEqual(res.returncode, 1, res.stderr)
            payload = json.loads(res.stdout)
            self.assertFalse(payload["ok"])
            joined = "\n".join(payload["errors"])
            self.assertIn("malformed log heading", joined)
            self.assertIn("malformed sha256 line", joined)

    def test_v2_symlinks_and_dotfiles_blocked(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kura-sym-") as td:
            base = Path(td)
            outside = base / "outside.md"
            outside.write_text("SECRET_OUTSIDE=1\n", encoding="utf-8")
            root = seed_synthetic_wiki(base / "w")
            (root / ".env").write_text("TOKEN=hidden\n", encoding="utf-8")
            sym = root / "notes" / "escape.md"
            sym.symlink_to(outside)

            r_env = run_cmd([str(self.bin), "read", ".env", "--root", str(root)])
            self.assertEqual(r_env.returncode, 1)

            r_sym = run_cmd([str(self.bin), "read", "notes/escape.md", "--root", str(root)])
            self.assertEqual(r_sym.returncode, 1)

            cand = base / "cand.md"
            cand.write_text(make_note_md("escape", "Escape", "overwrite"), encoding="utf-8")
            w_sym = run_cmd([str(self.bin), "write", "notes/escape.md", "--file", str(cand), "--root", str(root)])
            self.assertNotEqual(w_sym.returncode, 0)
            self.assertEqual(outside.read_text(encoding="utf-8"), "SECRET_OUTSIDE=1\n")

            v_res = run_cmd([str(self.bin), "validate", "--root", str(root), "--json"])
            self.assertEqual(v_res.returncode, 1)
            self.assertIn("symlink rejected", "\n".join(json.loads(v_res.stdout)["errors"]))

            # Symlinked index.md and symlinked domain dir must be rejected without reading outside targets.
            root2 = seed_synthetic_wiki(base / "w2")
            outside_idx = base / "outside-index.md"
            outside_idx.write_text("OUTSIDE_INDEX_MARKER\n", encoding="utf-8")
            (root2 / "index.md").unlink()
            (root2 / "index.md").symlink_to(outside_idx)
            outside_dom = base / "outside-dom"
            outside_dom.mkdir()
            (outside_dom / "leak.md").write_text(make_note_md("leak", "Leak", "OUTSIDE_DOM_MARKER"), encoding="utf-8")
            if (root2 / "markets").exists():
                shutil.rmtree(root2 / "markets")
            (root2 / "markets").symlink_to(outside_dom)
            v2_res = run_cmd([str(self.bin), "validate", "--root", str(root2), "--json"])
            self.assertEqual(v2_res.returncode, 1)
            v2_errs = "\n".join(json.loads(v2_res.stdout)["errors"])
            self.assertIn("index.md: symlink rejected", v2_errs)
            self.assertIn("markets: symlink rejected", v2_errs)
            self.assertNotIn("OUTSIDE_INDEX_MARKER", v2_errs)
            self.assertNotIn("OUTSIDE_DOM_MARKER", v2_errs)

    def test_v3_fail_closed_lock_and_dry_run_skips_lock(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kura-lock-") as td:
            base = Path(td)
            root_dry = seed_synthetic_wiki(base / "dry")
            cand = base / "note.md"
            cand.write_text(make_note_md("dry-note", "Dry", "body"), encoding="utf-8")
            r_dry = run_cmd([str(self.bin), "write", "notes/dry-note.md", "--file", str(cand), "--dry-run", "--root", str(root_dry)])
            self.assertEqual(r_dry.returncode, 0, r_dry.stderr)
            self.assertFalse((root_dry / ".cache" / "kura-write.lock").exists())

            root_lk = seed_synthetic_wiki(base / "lk")
            (root_lk / ".cache").write_text("regular-file", encoding="utf-8")
            r_lk = run_cmd([str(self.bin), "write", "notes/dry-note.md", "--file", str(cand), "--root", str(root_lk)])
            self.assertNotEqual(r_lk.returncode, 0)
            self.assertFalse((root_lk / "notes" / "dry-note.md").exists())

    def test_v4_json_evm_and_openssh_secrets_rejected(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kura-sec-") as td:
            base = Path(td)
            root = seed_synthetic_wiki(base / "w")
            j_secret = '{"private_key": "0x' + ("b" * 64) + '"}'
            pem_secret = "-----" + "BEGIN OPENSSH " + "PRIVATE KEY-----"
            (root / "inbox" / "j.json").write_text(j_secret + "\n", encoding="utf-8")
            (root / "inbox" / "k.txt").write_text(pem_secret + "\n", encoding="utf-8")
            res = run_cmd([str(self.bin), "validate", "--root", str(root), "--json"])
            self.assertEqual(res.returncode, 1)
            payload = json.loads(res.stdout)
            joined = "\n".join(payload["errors"])
            self.assertIn("evm_private_key_assignment", joined)
            self.assertIn("private_key_block", joined)

            # Legacy sk- key and Authorization: Bearer token rejected; env var placeholder allowed.
            root2 = seed_synthetic_wiki(base / "w-bearer")
            legacy_sk = "sk" + "-" + ("9" * 24)
            auth_hdr = "Authori" + "zation: Bea" + "rer "
            (root2 / "inbox" / "legacy.txt").write_text(f"token={legacy_sk}\n", encoding="utf-8")
            (root2 / "inbox" / "hdr.txt").write_text(f"{auth_hdr}tok_abcdef1234567890abcd\n", encoding="utf-8")
            (root2 / "inbox" / "safe.txt").write_text(f"{auth_hdr}$KURA_TOKEN\n", encoding="utf-8")
            res2 = run_cmd([str(self.bin), "validate", "--root", str(root2), "--json"])
            self.assertEqual(res2.returncode, 1)
            joined2 = "\n".join(json.loads(res2.stdout)["errors"])
            self.assertIn("openai_legacy_key", joined2)
            self.assertIn("http_bearer_token", joined2)
            self.assertNotIn("safe.txt", joined2)

    def test_v5_migrate_symlinks_rejected(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kura-mig-sym-") as td:
            base = Path(td)
            wiki = seed_synthetic_wiki(base / "w")
            mig_script = REPO_ROOT / "scripts" / "migrate_magpie_memory.py"
            mag_sym = base / "magpie-sym"
            outside_mag = base / "outside-mag"
            outside_mag.mkdir()
            mag_sym.symlink_to(outside_mag)
            r_mag_dir = run_cmd([sys.executable, str(mig_script), "--magpie-dir", str(mag_sym), "--wiki-root", str(wiki), "--dry-run"])
            self.assertNotEqual(r_mag_dir.returncode, 0)

            real_mag = base / "real-mag"
            real_mag.mkdir()
            outside_mem = base / "outside.md"
            outside_mem.write_text("---\nstatus: active\nkind: fact\norigin: agent\n---\n\nOUTSIDE_SECRET_MEM\n", encoding="utf-8")
            (real_mag / "m_escape.md").symlink_to(outside_mem)
            r_mag_file = run_cmd([sys.executable, str(mig_script), "--magpie-dir", str(real_mag), "--wiki-root", str(wiki), "--dry-run"])
            self.assertEqual(r_mag_file.returncode, 0, r_mag_file.stderr)
            self.assertIn("0 memories planned", r_mag_file.stdout)
            self.assertIn("skipping symlinked memory file", r_mag_file.stderr)

    def test_v5_deleted_manifest_payload_rejected(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kura-man-") as td:
            root = seed_synthetic_wiki(Path(td) / "w")
            snap = root / "sources" / "empty-snap"
            snap.mkdir(parents=True)
            (snap / "MANIFEST.sha256").write_text(("a" * 64) + "  gone.json\n", encoding="utf-8")
            res = run_cmd([str(self.bin), "validate", "--root", str(root), "--json"])
            self.assertEqual(res.returncode, 1)
            self.assertIn("missing listed file 'gone.json'", "\n".join(json.loads(res.stdout)["errors"]))

    def test_v6_mcp_invalid_utf8_batch_and_escaped_keys(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kura-mcp-sec-") as td:
            root = seed_synthetic_wiki(Path(td) / "w")
            with McpHttpClient(self.bin, root) as client:
                st1, r1 = client.send_raw_bytes(b"{\xff}")
                self.assertEqual(st1, 400)
                self.assertEqual(r1["error"]["code"], -32700)

                st2, r2 = client.send_raw_bytes(b"[]")
                self.assertEqual(st2, 400)
                self.assertEqual(r2["error"]["code"], -32600)

                client.ensure_session()
                esc = b'{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"\\u006eame":"wiki_read","\\u0061rguments":{"target":"alpha-trader"}}}'
                st3, resp3 = client.send_raw_bytes(esc)
                self.assertEqual(st3, 200)
                self.assertFalse(resp3["result"].get("isError", False))
                self.assertIn("Alpha Trader", resp3["result"]["content"][0]["text"])

    def test_v7_cli_flags_sync_index_and_json_parity(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kura-cli-") as td:
            root = seed_synthetic_wiki(Path(td) / "w")
            # Missing value on serve --root and bad numeric flag exit 2; removed mcp subcommand exits 2.
            self.assertEqual(run_cmd([str(self.bin), "serve", "--root"]).returncode, 2)
            self.assertEqual(run_cmd([str(self.bin), "mcp", "--root", str(root)]).returncode, 2)
            self.assertEqual(run_cmd([str(self.bin), "search", "alpha", "--top", "nope", "--root", str(root)]).returncode, 2)
            self.assertEqual(run_cmd([str(self.bin), "validate", "--bogus", "--root", str(root)]).returncode, 2)

            # sync-index --check-index --json reports drift and exits 1.
            si = run_cmd([str(self.bin), "sync-index", "--check-index", "--json", "--root", str(root)])
            self.assertEqual(si.returncode, 1, si.stdout)
            si_json = json.loads(si.stdout)
            self.assertFalse(si_json["index_md"]["in_sync"])

            # read --json and validate --json expose full typed fields.
            rd = json.loads(run_cmd([str(self.bin), "read", "alpha-trader", "--json", "--root", str(root)]).stdout)
            for field in ("ok", "title", "kind", "domain", "status", "confidence", "observed_at", "updated", "sha256"):
                self.assertIn(field, rd)
            val = json.loads(run_cmd([str(self.bin), "validate", "--json", "--root", str(root)]).stdout)
            for field in ("secret_hits", "stale_warnings", "inbound_connected", "manifests_ok"):
                self.assertIn(field, val)

    def test_v8_mcp_initialize_version(self) -> None:
        with McpHttpClient(self.bin, REPO_ROOT) as client:
            init = client.request("initialize", {})
            self.assertEqual(init["result"]["serverInfo"]["name"], "kura")
            self.assertTrue(len(init["result"]["serverInfo"]["version"]) > 0)

    def test_v9_mcp_interior_cr_and_stray_catalog_end_marker(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kura-edge-") as td:
            root = seed_synthetic_wiki(Path(td) / "w")
            # Interior \r inside a JSON string is rejected as invalid JSON over HTTP POST /mcp.
            with McpHttpClient(self.bin, root) as client:
                frame = b'{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"wiki_search","arguments":{"query":"alpha\rtrader"}}}'
                st, resp = client.send_raw_bytes(frame)
                self.assertEqual(st, 400)
                self.assertEqual(resp["error"]["code"], -32700)

            # A stray catalog:end before catalog:start must not corrupt index.md.
            idx = root / "index.md"
            idx_text = (
                f"---\nid: index\ntitle: Marked\nkind: index\ndomain: root\nupdated: {TODAY}\n---\n\n"
                "<!-- kura:catalog:end -->\nKeep header.\n"
                "<!-- kura:catalog:start -->\nold\n<!-- kura:catalog:end -->\nKeep footer.\n"
            )
            idx.write_text(idx_text, encoding="utf-8")
            sy = run_cmd([str(self.bin), "sync-index", "--sync-index", "--root", str(root)])
            self.assertEqual(sy.returncode, 0, sy.stderr)
            after = idx.read_text(encoding="utf-8")
            self.assertIn("Keep header.", after)
            self.assertIn("Keep footer.", after)
            self.assertIn("markets/entities/alpha-trader.md", after)
            self.assertNotIn("\nold\n", after)

    def test_v6_repo_invariants_script_catches_past_mistakes(self) -> None:
        script = REPO_ROOT / "scripts" / "check_repo_invariants.py"
        ok_res = run_cmd([sys.executable, str(script), "--root", str(REPO_ROOT)])
        self.assertEqual(ok_res.returncode, 0, ok_res.stderr + ok_res.stdout)

        with tempfile.TemporaryDirectory(prefix="kura-inv-") as td:
            fake = Path(td)
            (fake / "core").mkdir()
            (fake / "app").mkdir()
            # 1. line_limit (>500 lines)
            (fake / "core" / "too_long.blood").write_text("\n" * 501, encoding="utf-8")
            # 2. single_recall_owner
            pack_call = "pack_recall" + "_response("
            (fake / "app" / "bad_recall.blood").write_text(f"fn f() {{ {pack_call}1) }}\n", encoding="utf-8")
            # 3. vector_space_boundary (raw upsert + reset inside single-item write hook)
            up_call = "upsert_vector" + "_batch("
            rst_call = "reset_vector_space" + "_for_sync("
            (fake / "app" / "embed_client.blood").write_text(
                f"pub fn embed_saved_memory_if_enabled() {{\n  {rst_call}1)\n  {up_call}1)\n}}\n",
                encoding="utf-8",
            )
            # 4. http_get_readonly
            (fake / "app" / "http").mkdir(parents=True, exist_ok=True)
            (fake / "app" / "http" / "server.blood").write_text(
                "priv fn register_http_routes() {}\npriv fn handle_api_search() {\n  let x = IndexOptions { rebuild: true, in_memory: true }\n}\n",
                encoding="utf-8",
            )
            (fake / "app" / "bad_enum.blood").write_text(
                "pub const MEMORY_KIND_ENUM: [str; 1] = [\"fact\"]\n",
                encoding="utf-8",
            )
            # 5. no_secrets_or_personal_data + 6. no_typographic_dashes + 7. canonical_telemetry_rotation + expired exception
            fake_tok = "gh" + "p_" + ("A" * 36)
            bad_rot = "kura-telemetry." + "prev.jsonl"
            em_dash = "\u2014"
            exc_tag = "kura-invariant" + "-ok: temp (expires 2020-01-01, approved qa)"
            fake_home = "/home/" + "alice/secret"
            (fake / "README.md").write_text(
                f"token {fake_tok}\npath {fake_home}\nlog {bad_rot}\ndash {em_dash}\n// {exc_tag}\n",
                encoding="utf-8",
            )
            # 8. blood_runtime_traps + 9. single_vec_cos_threshold + 10. no_syscalls_under_cache_mutex + untracked/.sh coverage
            (fake / "scripts").mkdir()
            (fake / "scripts" / "bad_install.sh").write_text(f"echo {fake_home}\n", encoding="utf-8")
            sdot = "i8x32" + ".sdot"
            pragma_ts = "PRAGMA " + "temp_store"
            cnt_sql = "SELECT COUNT(*) " + "FROM docs"
            tasks_ns = "std." + "tasks." + "run_workers"
            cos_lit = "cos < " + "0.65"
            (fake / "core" / "bad_traps.blood").write_text(
                f"fn g() {{ {sdot}(1); {pragma_ts}; {cnt_sql}; {tasks_ns}; if {cos_lit} {{}} }}\n", encoding="utf-8"
            )
            (fake / "embed").mkdir()
            (fake / "embed" / "bad_simd.blood").write_text(f"fn s() {{ {sdot}(1) }}\n", encoding="utf-8")
            (fake / "runtime").mkdir()
            (fake / "runtime" / "cache.blood").write_text(
                "fn h() { with_mutex<L2SnapSlot, ()>(c.l2, { slot => stat_dir_paths_match(a, b) }) }\n",
                encoding="utf-8",
            )
            bsq_open = "bsqlite." + "Database.open("
            (fake / "runtime" / "bad_vec.blood").write_text(f"fn v() {{ {up_call}1) }}\n", encoding="utf-8")
            (fake / "runtime" / "bad_sql.blood").write_text(f"fn d() {{ let _ = {bsq_open}\"x\") }}\n", encoding="utf-8")
            (fake / "app" / "http" / "cache.blood").write_text(
                "fn w() { let _ = std.sys.Fs.write_atomic(\"x\", \"y\"); let _ = kura_core.validate_wiki(r, o) }\n",
                encoding="utf-8",
            )
            run_cmd(["git", "init", "-q", str(fake)])
            bad_res = run_cmd([sys.executable, str(script), "--root", str(fake), "--today", "2026-12-26"])
            self.assertNotEqual(bad_res.returncode, 0)
            out = bad_res.stderr
            for rule in (
                "[line_limit]",
                "[single_recall_owner]",
                "[vector_space_boundary]",
                "[http_get_readonly]",
                "[no_secrets_or_personal_data]",
                "[no_typographic_dashes]",
                "[canonical_telemetry_rotation]",
                "[exception_expired]",
                "[blood_runtime_traps]",
                "[single_vec_cos_threshold]",
                "[no_syscalls_under_cache_mutex]",
                "[single_safe_write_boundary]",
                "[single_service_facade]",
                "[single_route_table]",
                "[single_domain_enums]",
                "[single_sqlite_open_boundary]",
            ):
                self.assertIn(rule, out, f"missing {rule} in:\n{out}")
            self.assertIn("scripts/bad_install.sh", out)
            self.assertIn("core/too_long.blood", out)
            self.assertIn("embed/bad_simd.blood", out)
            self.assertIn("runtime/bad_vec.blood", out)
            self.assertIn("runtime/bad_sql.blood", out)

    def test_v10_http_security_overflow_and_mcp_delete_race(self) -> None:
        import socket
        import threading
        with tempfile.TemporaryDirectory(prefix="kura-sec-hard-") as td:
            root = seed_synthetic_wiki(Path(td) / "w")
            proc = subprocess.Popen(
                [str(self.bin), "serve", "--root", str(root), "--host", "127.0.0.1", "--port", "0"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            port = 0
            assert proc.stderr is not None
            for line in proc.stderr:
                if "listening on http://" in line:
                    port = int(line.split("127.0.0.1:")[1].split("/")[0])
                    break
            self.assertGreater(port, 0)

            def raw_http(payload: str) -> tuple[str, dict[str, str], bytes]:
                with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
                    s.sendall(payload.encode("utf-8"))
                    data = b""
                    while True:
                        chunk = s.recv(4096)
                        if not chunk:
                            break
                        data += chunk
                head, _, body = data.partition(b"\r\n\r\n")
                lines = head.decode("latin1").splitlines()
                status_line = lines[0] if lines else ""
                hdrs: dict[str, str] = {}
                for ln in lines[1:]:
                    if ":" in ln:
                        k, v = ln.split(":", 1)
                        hdrs[k.strip().lower()] = v.strip()
                return status_line, hdrs, body

            try:
                # 1. Extreme days must not crash the server with integer_overflow trap.
                st, _, _ = raw_http(f"GET /api/stats?days=999999999999999 HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n\r\n")
                self.assertTrue(st.startswith("HTTP/1.1 200"), st)
                self.assertIsNone(proc.poll())

                # 2. Duplicate Origin (good + evil) rejected with 403 and no ACAO reflection.
                for req_head in (
                    f"GET /api/pages HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nOrigin: http://localhost:3000\r\nOrigin: https://evil.com\r\nConnection: close\r\n\r\n",
                    f"OPTIONS /mcp HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nOrigin: http://localhost:3000\r\nOrigin: https://evil.com\r\nConnection: close\r\n\r\n",
                ):
                    st, hdrs, _ = raw_http(req_head)
                    self.assertTrue(st.startswith("HTTP/1.1 403"), f"{req_head!r} -> {st}")
                    self.assertNotIn("access-control-allow-origin", hdrs)

                init_body = '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-11-25","capabilities":{},"clientInfo":{"name":"t","version":"1"}}}'
                st, hdrs, _ = raw_http(
                    f"POST /mcp HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nOrigin: http://localhost:3000\r\nOrigin: https://evil.com\r\n"
                    f"Content-Type: application/json\r\nAccept: application/json, text/event-stream\r\nContent-Length: {len(init_body)}\r\nConnection: close\r\n\r\n{init_body}"
                )
                self.assertTrue(st.startswith("HTTP/1.1 403"), st)
                self.assertNotIn("access-control-allow-origin", hdrs)

                # 3. OPTIONS /mcp rejects untrusted Host in unauthenticated mode.
                st, hdrs, _ = raw_http("OPTIONS /mcp HTTP/1.1\r\nHost: evil.example\r\nOrigin: http://localhost:3000\r\nConnection: close\r\n\r\n")
                self.assertTrue(st.startswith("HTTP/1.1 403"), st)
                self.assertNotIn("access-control-allow-origin", hdrs)

                # 4. Concurrent tools/call + DELETE /mcp must never return empty 200 OK.
                empty_200 = 0
                lock = threading.Lock()
                for _ in range(40):
                    st, hdrs, _ = raw_http(
                        f"POST /mcp HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nContent-Type: application/json\r\n"
                        f"Accept: application/json, text/event-stream\r\nContent-Length: {len(init_body)}\r\nConnection: close\r\n\r\n{init_body}"
                    )
                    self.assertTrue(st.startswith("HTTP/1.1 200"), st)
                    sid = hdrs["mcp-session-id"]
                    call_body = '{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"wiki_search","arguments":{"query":"alpha"}}}'
                    call_req = (
                        f"POST /mcp HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nMcp-Session-Id: {sid}\r\nMCP-Protocol-Version: 2025-11-25\r\n"
                        f"Content-Type: application/json\r\nAccept: application/json, text/event-stream\r\nContent-Length: {len(call_body)}\r\nConnection: close\r\n\r\n{call_body}"
                    )
                    del_req = (
                        f"DELETE /mcp HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nMcp-Session-Id: {sid}\r\n"
                        f"MCP-Protocol-Version: 2025-11-25\r\nConnection: close\r\n\r\n"
                    )
                    def worker_call() -> None:
                        nonlocal empty_200
                        cst, _, cbody = raw_http(call_req)
                        if cst.startswith("HTTP/1.1 200") and len(cbody.strip()) == 0:
                            with lock:
                                empty_200 += 1
                    ts = [threading.Thread(target=worker_call) for _ in range(4)]
                    td_th = threading.Thread(target=lambda: raw_http(del_req))
                    for t in ts:
                        t.start()
                    td_th.start()
                    for t in ts:
                        t.join()
                    td_th.join()
                self.assertEqual(empty_200, 0)
            finally:
                proc.terminate()
                proc.wait(timeout=5)


if __name__ == "__main__":
    unittest.main()
