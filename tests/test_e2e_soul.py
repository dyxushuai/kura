"""End-to-end tests for config-driven `kura soul` CLI, validation, and MCP resources."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from e2e_helpers import (
    McpHttpClient,
    make_synthetic_pat_secret,
    resolve_kura_bin,
    run_cmd,
    seed_synthetic_wiki,
)


class KuraSoulE2ETest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.kura_bin = resolve_kura_bin()

    def _run_with_home(self, args: list[str], home: Path, *, cfg: Path | None = None):
        env = os.environ.copy()
        env["HOME"] = str(home)
        env["KURA_NO_TELEMETRY"] = "1"
        env.pop("KURA_SOUL_CONFIG", None)
        full = [str(self.kura_bin), *args]
        if cfg is not None:
            full.extend(["--config", str(cfg)])
        return run_cmd(full, env=env)

    def test_soul_lifecycle_presets_init_add_sync_drift_diff_rm(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            wiki = base / "wiki"
            home = base / "home"
            seed_synthetic_wiki(wiki)
            (home / ".claude").mkdir(parents=True)
            (home / ".cursor").mkdir(parents=True)
            claude_md = home / ".claude" / "CLAUDE.md"
            claude_md.write_text("# Local Claude Note\nKeep this.\n", encoding="utf-8")

            (wiki / "soul.md").write_text("# Base Soul\nBe concise and verify.\n", encoding="utf-8")
            (wiki / "soul").mkdir()
            (wiki / "soul" / "claude.md").write_text("## Claude Override\nUse tools directly.\n", encoding="utf-8")

            # presets
            p = self._run_with_home(["soul", "presets", "--json"], home)
            self.assertEqual(p.returncode, 0, p.stderr)
            presets = json.loads(p.stdout)
            names = {row["agent"] for row in presets}
            self.assertTrue({"claude", "codex", "agy", "pi", "cursor"}.issubset(names))

            # init auto-detects only claude and cursor
            p = self._run_with_home(["soul", "init", "--root", str(wiki), "--json"], home)
            self.assertEqual(p.returncode, 0, p.stderr)
            cfg = json.loads(p.stdout)
            self.assertEqual({t["agent"] for t in cfg["targets"]}, {"claude", "cursor"})

            # add custom agent
            custom_file = home / ".custom" / "RULES.md"
            p = self._run_with_home(["soul", "add", "mybot", str(custom_file)], home)
            self.assertEqual(p.returncode, 0, p.stderr)

            # disable mybot
            p = self._run_with_home(["soul", "disable", "mybot"], home)
            self.assertEqual(p.returncode, 0, p.stderr)

            # dry-run leaves files untouched
            p = self._run_with_home(["soul", "sync", "--dry-run", "--json"], home)
            self.assertEqual(p.returncode, 0, p.stderr)
            dry = json.loads(p.stdout)
            self.assertTrue(dry["ok"])
            self.assertEqual(dry["changed"], 2)
            self.assertEqual(claude_md.read_text(encoding="utf-8"), "# Local Claude Note\nKeep this.\n")

            # sync writes claude (fence) and cursor (replace + frontmatter), skips disabled mybot
            p = self._run_with_home(["soul", "sync", "--quiet"], home)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertEqual(p.stdout, "")
            self.assertFalse(custom_file.exists())

            c_txt = claude_md.read_text(encoding="utf-8")
            self.assertIn("# Local Claude Note\nKeep this.", c_txt)
            self.assertIn("<!-- kura:soul:begin", c_txt)
            self.assertIn("## Claude Override", c_txt)

            cur_txt = (home / ".cursor" / "rules" / "kura-soul.mdc").read_text(encoding="utf-8")
            self.assertTrue(cur_txt.startswith("---\ndescription: Kura L0 soul rules\nalwaysApply: true\n---"))
            self.assertIn("# Base Soul", cur_txt)
            self.assertNotIn("## Claude Override", cur_txt)

            # status --check green
            p = self._run_with_home(["soul", "status", "--check"], home)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertIn("in_sync", p.stdout)

            # drift triggers exit 1 for status --check and diff
            (wiki / "soul.md").write_text("# Base Soul\nBe concise and verify twice.\n", encoding="utf-8")
            p = self._run_with_home(["soul", "status", "--check"], home)
            self.assertEqual(p.returncode, 1)
            p = self._run_with_home(["soul", "diff", "claude"], home)
            self.assertEqual(p.returncode, 1)
            self.assertIn("verify twice", p.stdout)

            # render standalone
            p = self._run_with_home(["soul", "render", "claude"], home)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertIn("verify twice", p.stdout)
            self.assertIn("## Claude Override", p.stdout)

            # enable mybot and sync
            self.assertEqual(self._run_with_home(["soul", "enable", "mybot"], home).returncode, 0)
            self.assertEqual(self._run_with_home(["soul", "sync"], home).returncode, 0)
            self.assertTrue(custom_file.exists())

            # rm --clean strips fence (claude) and removes replace file (cursor)
            self.assertEqual(self._run_with_home(["soul", "rm", "claude", "--clean"], home).returncode, 0)
            after_rm = claude_md.read_text(encoding="utf-8")
            self.assertIn("# Local Claude Note\nKeep this.", after_rm)
            self.assertNotIn("kura:soul:begin", after_rm)

            self.assertEqual(self._run_with_home(["soul", "rm", "cursor", "--clean"], home).returncode, 0)
            self.assertFalse((home / ".cursor" / "rules" / "kura-soul.mdc").exists())

    def test_soul_rejects_secrets_symlinks_and_exposes_mcp_resources(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            wiki = base / "wiki"
            home = base / "home"
            home.mkdir()
            seed_synthetic_wiki(wiki)

            # Without soul.md, kura://soul is NOT listed
            with McpHttpClient(self.kura_bin, wiki) as client:
                rlist = client.request("resources/list", {})
                uris = {r["uri"] for r in rlist["result"]["resources"]}
                self.assertNotIn("kura://soul", uris)

            (wiki / "soul.md").write_text("# Clean Soul\nSafe rules.\n", encoding="utf-8")
            (wiki / "soul").mkdir()
            (wiki / "soul" / "pi.md").write_text("## Pi\nMinimal.\n", encoding="utf-8")

            # Validate passes cleanly
            v = run_cmd([str(self.kura_bin), "validate", "--root", str(wiki), "--strict-graph"])
            self.assertEqual(v.returncode, 0, v.stderr + v.stdout)

            # MCP exposes kura://soul and kura://soul/<agent>
            with McpHttpClient(self.kura_bin, wiki) as client:
                rlist = client.request("resources/list", {})
                uris = {r["uri"] for r in rlist["result"]["resources"]}
                self.assertIn("kura://soul", uris)

                rbase = client.request("resources/read", {"uri": "kura://soul"})
                self.assertIn("# Clean Soul", rbase["result"]["contents"][0]["text"])

                rpi = client.request("resources/read", {"uri": "kura://soul/pi"})
                ptxt = rpi["result"]["contents"][0]["text"]
                self.assertIn("# Clean Soul", ptxt)
                self.assertIn("## Pi", ptxt)

                rbad = client.request("resources/read", {"uri": "kura://soul/../index"})
                self.assertIn("error", rbad)

            # Symlink target rejected by sync
            decoy = base / "decoy.md"
            decoy.write_text("do not touch\n", encoding="utf-8")
            link = home / "linked.md"
            os.symlink(decoy, link)
            self.assertEqual(self._run_with_home(["soul", "init", "--root", str(wiki)], home).returncode, 0)
            self.assertEqual(self._run_with_home(["soul", "add", "linked", str(link)], home).returncode, 0)
            ps = self._run_with_home(["soul", "sync"], home)
            self.assertEqual(ps.returncode, 1)
            self.assertEqual(decoy.read_text(encoding="utf-8"), "do not touch\n")

            # Symlinked ancestor directory rejected by sync and rm --clean
            outside_dir = base / "outside-dir"
            outside_dir.mkdir()
            outside_file = outside_dir / "CLAUDE.md"
            outside_file.write_text("keep outside\n", encoding="utf-8")
            linked_dir = home / ".linked-dir"
            os.symlink(outside_dir, linked_dir)
            anc_target = linked_dir / "CLAUDE.md"
            self.assertEqual(self._run_with_home(["soul", "add", "anc", str(anc_target)], home).returncode, 0)
            ps_anc = self._run_with_home(["soul", "sync", "anc"], home)
            self.assertEqual(ps_anc.returncode, 1)
            self.assertIn("symlink ancestor rejected", ps_anc.stdout + ps_anc.stderr)
            self.assertEqual(outside_file.read_text(encoding="utf-8"), "keep outside\n")
            rm_anc = self._run_with_home(["soul", "rm", "anc", "--clean"], home)
            self.assertEqual(rm_anc.returncode, 1)
            self.assertEqual(outside_file.read_text(encoding="utf-8"), "keep outside\n")

            # Symlinked --config parent directory rejected
            outside_cfg_dir = base / "outside-cfg"
            outside_cfg_dir.mkdir()
            linked_cfg_dir = home / ".linked-cfg"
            os.symlink(outside_cfg_dir, linked_cfg_dir)
            bad_cfg = linked_cfg_dir / "soul.json"
            init_bad = self._run_with_home(["soul", "init", "--root", str(wiki)], home, cfg=bad_cfg)
            self.assertEqual(init_bad.returncode, 1)
            self.assertIn("symlink ancestor rejected", init_bad.stdout + init_bad.stderr)
            self.assertFalse((outside_cfg_dir / "soul.json").exists())

            # Oversized soul warns in validate (>8192 chars default)
            (wiki / "soul.md").write_text("# Big\n" + ("x" * 8300) + "\n", encoding="utf-8")
            vw = run_cmd([str(self.kura_bin), "validate", "--root", str(wiki), "--strict-graph", "--json"])
            self.assertEqual(vw.returncode, 0, vw.stderr)
            wdata = json.loads(vw.stdout)
            self.assertTrue(any("8192-char" in w for w in wdata["warnings"]))

            # Secret in soul.md rejected by render and validate
            (wiki / "soul.md").write_text(f"# Leak\n{make_synthetic_pat_secret()}\n", encoding="utf-8")
            self.assertEqual(self._run_with_home(["soul", "render", "--root", str(wiki)], home).returncode, 1)
            vs = run_cmd([str(self.kura_bin), "validate", "--root", str(wiki), "--strict-graph"])
            self.assertEqual(vs.returncode, 1)

    def test_soul_configurable_warn_bytes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            wiki = base / "wiki"
            home = base / "home"
            seed_synthetic_wiki(wiki)
            (home / ".claude").mkdir(parents=True)
            (wiki / "soul.md").write_text("# Big\n" + ("x" * 4200) + "\n", encoding="utf-8")

            # soul.json without warn_bytes/warn_chars defaults to 8192 Unicode chars (CJK-fair: 3000 CJK = 9000B passes!)
            (wiki / "soul.md").write_text("中" * 3000 + "\n", encoding="utf-8")
            legacy_cfg = home / ".config" / "kura" / "legacy.json"
            legacy_cfg.parent.mkdir(parents=True)
            legacy_cfg.write_text(json.dumps({
                "version": 1,
                "root": str(wiki),
                "targets": [{"agent": "claude", "path": str(home / ".claude" / "CLAUDE.md"), "mode": "fence", "enabled": True}],
            }), encoding="utf-8")
            pl = self._run_with_home(["soul", "status", "--json"], home, cfg=legacy_cfg)
            self.assertEqual(pl.returncode, 0, pl.stderr)
            ld = json.loads(pl.stdout)
            self.assertEqual(ld["results"][0]["budget_chars"], 8192)
            self.assertIsNone(ld["results"][0].get("budget_bytes"))
            self.assertEqual(len(ld["warnings"]), 0)

            # Legacy soul.json WITH explicit warn_bytes still honors byte mode
            legacy_bytes_cfg = home / ".config" / "kura" / "legacy-bytes.json"
            legacy_bytes_cfg.write_text(json.dumps({
                "version": 1, "root": str(wiki), "warn_bytes": 4096,
                "targets": [{"agent": "claude", "path": str(home / ".claude" / "CLAUDE.md"), "mode": "fence", "enabled": True}],
            }), encoding="utf-8")
            plb = self._run_with_home(["soul", "status", "--json"], home, cfg=legacy_bytes_cfg)
            self.assertEqual(plb.returncode, 0, plb.stderr)
            ldb = json.loads(plb.stdout)
            self.assertEqual(ldb["results"][0]["budget_bytes"], 4096)
            self.assertEqual(len(ldb["warnings"]), 1)

            # Switch back to ASCII > 4096B for byte-mode override tests
            (wiki / "soul.md").write_text("# Big\n" + ("x" * 4200) + "\n", encoding="utf-8")

            # init --warn-bytes 5000 stores global limit; add preserves it and sets per-target limit
            p = self._run_with_home(["soul", "init", "--root", str(wiki), "--warn-bytes", "5000", "--json"], home)
            self.assertEqual(p.returncode, 0, p.stderr)
            cfg = json.loads(p.stdout)
            self.assertEqual(cfg["warn_bytes"], 5000)

            p_add = self._run_with_home(["soul", "add", "agy", str(home / ".gemini" / "GEMINI.md"), "--warn-bytes", "3000", "--json"], home)
            self.assertEqual(p_add.returncode, 0, p_add.stderr)
            cfg2 = json.loads(p_add.stdout)
            self.assertEqual(cfg2["warn_bytes"], 5000)
            agy_t = next(t for t in cfg2["targets"] if t["agent"] == "agy")
            self.assertEqual(agy_t["warn_bytes"], 3000)

            # status respects per-target budget (agy warns at 3000, claude quiet at 5000)
            ps = self._run_with_home(["soul", "status", "--json"], home)
            self.assertEqual(ps.returncode, 0, ps.stderr)
            sd = json.loads(ps.stdout)
            by_agent = {r["agent"]: r for r in sd["results"]}
            self.assertEqual(by_agent["claude"]["budget_bytes"], 5000)
            self.assertEqual(by_agent["claude"]["warn"], "")
            self.assertEqual(by_agent["agy"]["budget_bytes"], 3000)
            self.assertIn("3000B", by_agent["agy"]["warn"])

            # --warn-bytes 0 disables globally (overrides per-target)
            p0 = self._run_with_home(["soul", "status", "--warn-bytes", "0", "--json"], home)
            self.assertEqual(p0.returncode, 0, p0.stderr)
            d0 = json.loads(p0.stdout)
            self.assertEqual(d0["warnings"], [])
            self.assertEqual(d0["results"][0]["budget_bytes"], 0)

            # KURA_SOUL_WARN_BYTES and KURA_SOUL_WARN_CHARS env overrides and exit 2 on invalid values
            env = os.environ.copy()
            env["HOME"] = str(home)
            env["KURA_NO_TELEMETRY"] = "1"
            env["KURA_SOUL_WARN_BYTES"] = "5000"
            pv = run_cmd([str(self.kura_bin), "validate", "--root", str(wiki), "--strict-graph", "--json"], env=env)
            self.assertEqual(pv.returncode, 0, pv.stderr)
            pv_warns = json.loads(pv.stdout)["warnings"]
            # Base soul.md stays quiet under 5000B env default; per-target agy (3000B) still warns without soul/agy.md.
            self.assertFalse(any(w.startswith("soul.md:") for w in pv_warns), msg=pv_warns)
            self.assertTrue(any("soul.md (agy):" in w and "3000B" in w for w in pv_warns), msg=pv_warns)
            env_c = os.environ.copy()
            env_c["HOME"] = str(home)
            env_c["KURA_NO_TELEMETRY"] = "1"
            env_c["KURA_SOUL_WARN_CHARS"] = "100"
            pvc = run_cmd([str(self.kura_bin), "validate", "--root", str(wiki), "--strict-graph", "--json"], env=env_c)
            self.assertEqual(pvc.returncode, 0, pvc.stderr)
            self.assertTrue(any("100-char L0 budget" in w for w in json.loads(pvc.stdout)["warnings"]))
            pv0 = run_cmd([str(self.kura_bin), "validate", "--root", str(wiki), "--soul-warn-bytes", "0", "--strict-graph", "--json"])
            self.assertEqual(pv0.returncode, 0, pv0.stderr)
            self.assertFalse(any("L0 budget" in w for w in json.loads(pv0.stdout)["warnings"]))

            for bad_key in ("KURA_SOUL_WARN_BYTES", "KURA_SOUL_WARN_CHARS"):
                bad_env = os.environ.copy()
                bad_env["HOME"] = str(home)
                bad_env["KURA_NO_TELEMETRY"] = "1"
                bad_env[bad_key] = "5k"
                pb = run_cmd([str(self.kura_bin), "validate", "--root", str(wiki), "--strict-graph"], env=bad_env)
                self.assertEqual(pb.returncode, 2, pb.stdout + pb.stderr)

            # set-budget default (chars default), --unit bytes, inherit, and non-destructive soul add
            p_defc = self._run_with_home(["soul", "set-budget", "default", "4800", "--json"], home)
            self.assertEqual(p_defc.returncode, 0, p_defc.stderr)
            defc = json.loads(p_defc.stdout)
            self.assertEqual(defc["warn_chars"], 4800)
            self.assertIsNone(defc.get("warn_bytes"))
            self.assertEqual(self._run_with_home(["soul", "add", "cursor", str(home / ".custom" / "rules.md"), "--mode", "fence", "--disabled"], home).returncode, 0)
            p_upd = self._run_with_home(["soul", "add", "cursor", "--warn-bytes", "7000", "--json"], home)
            self.assertEqual(p_upd.returncode, 0, p_upd.stderr)
            cur_t = next(t for t in json.loads(p_upd.stdout)["targets"] if t["agent"] == "cursor")
            self.assertEqual(cur_t["path"], str(home / ".custom" / "rules.md"))
            self.assertEqual(cur_t["mode"], "fence")
            self.assertFalse(cur_t["enabled"])
            self.assertEqual(cur_t["warn_bytes"], 7000)
            p_ub = self._run_with_home(["soul", "set-budget", "cursor", "6500", "--unit", "bytes", "--json"], home)
            self.assertEqual(p_ub.returncode, 0, p_ub.stderr)
            cur_tb = next(t for t in json.loads(p_ub.stdout)["targets"] if t["agent"] == "cursor")
            self.assertEqual(cur_tb["warn_bytes"], 6500)
            self.assertIsNone(cur_tb.get("warn_chars"))
            p_inh = self._run_with_home(["soul", "set-budget", "cursor", "inherit", "--json"], home)
            self.assertEqual(p_inh.returncode, 0, p_inh.stderr)
            cur_t2 = next(t for t in json.loads(p_inh.stdout)["targets"] if t["agent"] == "cursor")
            self.assertIsNone(cur_t2.get("warn_bytes"))
            self.assertIsNone(cur_t2.get("warn_chars"))

            # maintain --soul-warn-bytes emits soul_budget action item
            pm = run_cmd([str(self.kura_bin), "maintain", "--root", str(wiki), "--soul-warn-bytes", "4096", "--json"])
            self.assertEqual(pm.returncode, 0, pm.stderr)
            mdata = json.loads(pm.stdout)
            self.assertTrue(any(a["category"] == "soul_budget" for a in mdata["action_items"]), msg=mdata["action_items"])

            # Exact N vs N+1 rendered byte boundary (base body + trailing newline)
            exact_4096 = "x" * 4095
            (wiki / "soul.md").write_text(exact_4096 + "\n", encoding="utf-8")
            ve = run_cmd([str(self.kura_bin), "validate", "--root", str(wiki), "--soul-warn-bytes", "4096", "--strict-graph", "--json"])
            self.assertFalse(any("L0 budget" in w for w in json.loads(ve.stdout)["warnings"]))
            (wiki / "soul.md").write_text(exact_4096 + "y\n", encoding="utf-8")
            vo = run_cmd([str(self.kura_bin), "validate", "--root", str(wiki), "--soul-warn-bytes", "4096", "--strict-graph", "--json"])
            self.assertTrue(any("4097" in w for w in json.loads(vo.stdout)["warnings"]))

    def test_in_service_soul_backrun_singleflight_and_sigterm(self) -> None:
        import re
        import signal
        import time
        import urllib.error
        import urllib.request

        def _req(url: str, body: dict | None = None) -> tuple[int, dict]:
            data = json.dumps(body).encode() if body is not None else None
            headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"} if body is not None else {}
            r = urllib.request.Request(url, data=data, headers=headers, method="POST" if body is not None else "GET")
            try:
                with urllib.request.urlopen(r, timeout=5.0) as resp:
                    return resp.status, json.loads(resp.read().decode())
            except urllib.error.HTTPError as exc:
                return exc.code, json.loads(exc.read().decode())

        with tempfile.TemporaryDirectory(prefix="kura-backrun-e2e-") as td:
            base = Path(td)
            wiki = base / "wiki"
            seed_synthetic_wiki(wiki)
            (wiki / "soul.md").write_text("# Big\n" + ("a" * 4200) + "\n", encoding="utf-8")
            cfg = base / "soul.json"
            cfg.write_text(json.dumps({
                "version": 1, "root": str(wiki), "warn_bytes": 4096,
                "targets": [{"agent": "claude", "path": str(base / "CLAUDE.md"), "mode": "fence", "enabled": True}],
            }), encoding="utf-8")
            proc = __import__("subprocess").Popen(
                [str(self.kura_bin), "serve", "--root", str(wiki), "--host", "127.0.0.1", "--port", "0", "--soul-config", str(cfg)],
                stdout=__import__("subprocess").PIPE, stderr=__import__("subprocess").PIPE, text=True,
            )
            try:
                disc = wiki / ".cache" / "kura-serve.json"
                url = ""
                for _ in range(60):
                    if disc.exists():
                        url = json.loads(disc.read_text(encoding="utf-8"))["url"]
                        break
                    time.sleep(0.05)
                self.assertTrue(url)
                # Singleflight: 1st recall gets trim prompt in warnings; 2nd does not.
                secret_q = "UNIQUE_QUERY_SENTINEL_9911"
                _, r1 = _req(f"{url}/api/recall", {"query": secret_q, "mode": "strict"})
                _, r2 = _req(f"{url}/api/recall", {"query": secret_q, "mode": "strict"})
                w1 = r1.get("warnings", [])
                self.assertEqual(len(w1), 1, msg=r1)
                self.assertIn("[kura:soul_trim_requested base_sha256=", w1[0])
                self.assertIn("soul_propose_trim", w1[0])
                self.assertNotIn(secret_q, w1[0])
                self.assertEqual(r2.get("warnings", []), [], msg=r2)
                m = re.search(r"base_sha256=([0-9a-f]+)", w1[0])
                assert m is not None
                fp = m.group(1)

                _, h1 = _req(f"{url}/health")
                sb1 = h1.get("soul_backrun", {})
                self.assertTrue(sb1.get("enabled"))
                self.assertEqual(sb1.get("mode"), "caller_prompt")
                self.assertTrue(sb1.get("lease_active"))
                self.assertEqual(sb1.get("prompts_issued"), 1)

                # MCP soul_propose_trim: wrong base_sha256 and secret fail; valid succeeds.
                _, mcp_stale = _req(f"{url}/mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "soul_propose_trim", "arguments": {"base_sha256": "deadbeef", "content": "# Trimmed\n"}}})
                self.assertTrue(mcp_stale["result"]["isError"])
                _, mcp_sec = _req(f"{url}/mcp", {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "soul_propose_trim", "arguments": {"base_sha256": fp, "content": "leaked " + make_synthetic_pat_secret()}}})
                self.assertTrue(mcp_sec["result"]["isError"])
                _, mcp_ok = _req(f"{url}/mcp", {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "soul_propose_trim", "arguments": {"base_sha256": fp, "content": "# Proposed Soul Trim\nTrimmed cleanly.\n"}}})
                self.assertFalse(mcp_ok["result"]["isError"], msg=mcp_ok)

                _, h2 = _req(f"{url}/health")
                sb2 = h2.get("soul_backrun", {})
                self.assertFalse(sb2.get("lease_active"))
                self.assertEqual(sb2.get("submissions"), 1)
                self.assertTrue(sb2.get("proposal_ready"))

                _, prop = _req(f"{url}/api/soul/proposal")
                self.assertTrue(prop["exists"])
                self.assertEqual(prop["status"], "ready")
                self.assertEqual(prop["base_sha256"], fp)
                self.assertIn("Proposed Soul Trim", prop["content"])
                # soul.md must remain untouched
                self.assertIn("# Big", (wiki / "soul.md").read_text(encoding="utf-8"))
                st_s, srep = _req(f"{url}/api/soul/status")
                self.assertEqual(st_s, 200)
                self.assertEqual(srep["results"][0]["budget_bytes"], 4096)
            finally:
                proc.send_signal(signal.SIGTERM)
                self.assertEqual(proc.wait(timeout=5.0), 0)
            self.assertFalse(disc.exists())

    def test_soul_ownership_guards_and_relative_path(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kura-soul-own-") as td:
            base = Path(td)
            wiki = base / "wiki"
            home = base / "home"
            home.mkdir()
            seed_synthetic_wiki(wiki)
            (wiki / "soul.md").write_text("# Soul\nSafe.\n", encoding="utf-8")
            cfg = base / "soul.json"
            self.assertEqual(self._run_with_home(["soul", "init", "--root", str(wiki), "--config", str(cfg)], home).returncode, 0)
            target_a = base / "shared-rules.md"
            self.assertEqual(self._run_with_home(["soul", "add", "bot_a", str(target_a), "--config", str(cfg)], home).returncode, 0)
            # Duplicate destination owned by another agent is rejected (exit 2).
            dup = self._run_with_home(["soul", "add", "bot_b", str(target_a), "--config", str(cfg)], home)
            self.assertEqual(dup.returncode, 2, dup.stdout + dup.stderr)
            self.assertIn("already owned", dup.stderr)
            # Hand-edited unknown mode refuses --clean without deleting file.
            data = json.loads(cfg.read_text(encoding="utf-8"))
            target_u = base / "unknown-mode.md"
            target_u.write_text("KEEP ME\n", encoding="utf-8")
            data["targets"].append({"agent": "bot_u", "path": str(target_u), "mode": "bogus", "enabled": True})
            cfg.write_text(json.dumps(data), encoding="utf-8")
            rm_u = self._run_with_home(["soul", "rm", "bot_u", "--clean", "--config", str(cfg)], home)
            self.assertEqual(rm_u.returncode, 1)
            self.assertTrue(target_u.exists())
            # Shared path in hand-edited config skips --clean deletion.
            data["targets"].append({"agent": "bot_s", "path": str(target_a), "mode": "replace", "enabled": True})
            target_a.write_text("SHARED KEEP\n", encoding="utf-8")
            cfg.write_text(json.dumps(data), encoding="utf-8")
            rm_s = self._run_with_home(["soul", "rm", "bot_s", "--clean", "--config", str(cfg)], home)
            self.assertEqual(rm_s.returncode, 0, rm_s.stderr)
            self.assertTrue(target_a.exists())


if __name__ == "__main__":
    unittest.main()
