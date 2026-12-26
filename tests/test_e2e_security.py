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
    McpStdioClient,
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

    def test_v5_timer_and_migrate_symlinks_rejected(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kura-tmr-sym-") as td:
            base = Path(td)
            wiki = seed_synthetic_wiki(base / "w")
            outside_dir = base / "outside"
            outside_dir.mkdir()
            sym_dir = base / "sym-units"
            sym_dir.symlink_to(outside_dir)
            r_dir = run_cmd([str(self.bin), "timer", "render", "--root", str(wiki), "--out-dir", str(sym_dir)])
            self.assertEqual(r_dir.returncode, 1)
            self.assertFalse((outside_dir / "kura-maintain.service").exists())

            real_dir = base / "units"
            real_dir.mkdir()
            decoy_svc = base / "decoy.service"
            decoy_svc.write_text("KEEP_DECOY\n", encoding="utf-8")
            (real_dir / "kura-maintain.service").symlink_to(decoy_svc)
            r_file = run_cmd([str(self.bin), "timer", "render", "--root", str(wiki), "--out-dir", str(real_dir)])
            self.assertEqual(r_file.returncode, 1)
            self.assertEqual(decoy_svc.read_text(encoding="utf-8"), "KEEP_DECOY\n")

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
            proc = subprocess.Popen(
                [str(self.bin), "mcp", "--root", str(root)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            assert proc.stdin is not None and proc.stdout is not None
            try:
                proc.stdin.write(b"{\xff}\n")
                proc.stdin.flush()
                line1 = proc.stdout.readline()
                self.assertEqual(json.loads(line1)["error"]["code"], -32700)

                proc.stdin.write(b"[]\n")
                proc.stdin.flush()
                line2 = proc.stdout.readline()
                self.assertEqual(json.loads(line2)["error"]["code"], -32600)

                esc = b'{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"\\u006eame":"wiki_read","\\u0061rguments":{"target":"alpha-trader"}}}\n'
                proc.stdin.write(esc)
                proc.stdin.flush()
                line3 = proc.stdout.readline()
                resp3 = json.loads(line3)
                self.assertFalse(resp3["result"]["isError"])
                self.assertIn("Alpha Trader", resp3["result"]["content"][0]["text"])
            finally:
                proc.stdin.close()
                proc.wait(timeout=5.0)

    def test_v7_cli_flags_sync_index_and_json_parity(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kura-cli-") as td:
            root = seed_synthetic_wiki(Path(td) / "w")
            # Missing value on mcp --root and bad numeric flag exit 2.
            self.assertEqual(run_cmd([str(self.bin), "mcp", "--root"]).returncode, 2)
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

    def test_v8_timer_and_installer_validation(self) -> None:
        script = REPO_ROOT / "scripts" / "install_timer.sh"
        self.assertEqual(run_cmd(["bash", str(script), "--root"]).returncode, 2)
        self.assertEqual(run_cmd(["bash", str(script), "--name", "../bad", "--uninstall"]).returncode, 2)
        self.assertEqual(run_cmd([str(self.bin), "timer", "render", "--root", "."]).returncode, 1)
        self.assertEqual(run_cmd([str(self.bin), "timer", "render", "--root", "/tmp/w%u"]).returncode, 1)
        self.assertEqual(run_cmd([str(self.bin), "timer", "render", "--root", "/tmp/$VAR"]).returncode, 1)
        with McpStdioClient(self.bin, REPO_ROOT) as client:
            init = client.request("initialize", {})
            self.assertEqual(init["result"]["serverInfo"]["name"], "kura")
            self.assertTrue(len(init["result"]["serverInfo"]["version"]) > 0)
        # Keep os imported check clean: verify syntax of install_timer.sh.
        env = dict(os.environ)
        self.assertEqual(subprocess.run(["bash", "-n", str(script)], env=env, check=False).returncode, 0)

    def test_v9_mcp_interior_cr_and_stray_catalog_end_marker(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kura-edge-") as td:
            root = seed_synthetic_wiki(Path(td) / "w")
            # Interior \r inside a JSON string is preserved (not stripped by framing); \r\n ends the frame.
            proc = subprocess.Popen(
                [str(self.bin), "mcp", "--root", str(root)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            assert proc.stdin is not None and proc.stdout is not None
            try:
                frame = b'{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"wiki_search","arguments":{"query":"alpha\rtrader"}}}\r\n'
                proc.stdin.write(frame)
                proc.stdin.flush()
                resp = json.loads(proc.stdout.readline())
                self.assertEqual(resp["error"]["code"], -32700)
            finally:
                proc.stdin.close()
                proc.wait(timeout=5.0)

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
            (fake / "app" / "http_server.blood").write_text(
                "priv fn handle_api_search() {\n  let x = IndexOptions { rebuild: true, in_memory: true }\n}\n",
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
            (fake / "app" / "http_cache.blood").write_text(
                "fn h() { with_mutex<L2SnapSlot, ()>(c.l2, { slot => stat_dir_paths_match(a, b) }) }\n", encoding="utf-8"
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
            ):
                self.assertIn(rule, out, f"missing {rule} in:\n{out}")
            self.assertIn("scripts/bad_install.sh", out)
            self.assertIn("core/too_long.blood", out)


if __name__ == "__main__":
    unittest.main()
