"""End-to-end tests for kura CLI, Streamable HTTP MCP server, concurrency, and optional parity."""

from __future__ import annotations

import concurrent.futures
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from e2e_helpers import (  # noqa: E402
    McpHttpClient,
    TODAY,
    YESTERDAY,
    make_entity_md,
    make_note_md,
    make_synthetic_evm_secret,
    make_synthetic_pat_secret,
    resolve_kura_bin,
    run_cmd,
    seed_synthetic_wiki,
    sha256_bytes,
)

EXPECTED_TOOLS = {
    "wiki_search",
    "wiki_read",
    "wiki_write",
    "wiki_inbox_drop",
    "wiki_validate",
    "wiki_sync_index",
    "wiki_maintain",
    "wiki_list",
    "wiki_log_append",
    "memory_search",
    "memory_save",
    "memory_forget",
    "memory_list",
    "memory_promote",
    "kura_recall",
    "soul_propose_trim",
}


class TestKuraE2E(unittest.TestCase):
    kura_bin: Path

    @classmethod
    def setUpClass(cls) -> None:
        cls.kura_bin = resolve_kura_bin()

    def test_mcp_protocol_negotiation_framing_and_error_recovery(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kura-e2e-proto-") as td:
            root = seed_synthetic_wiki(Path(td) / "wiki")
            with McpHttpClient(self.kura_bin, root) as client:
                for ver in ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"):
                    r = client.request("initialize", {"protocolVersion": ver, "capabilities": {}})
                    self.assertEqual(r["result"]["protocolVersion"], ver)
                    self.assertEqual(r["result"]["serverInfo"]["name"], "kura")
                r_fb = client.request("initialize", {"protocolVersion": "1999-01-01", "capabilities": {}})
                self.assertEqual(r_fb["result"]["protocolVersion"], "2025-06-18")

                client.notify("notifications/initialized")
                r_ping = client.request("ping", req_id=42)
                self.assertEqual(r_ping["id"], 42)
                self.assertEqual(r_ping["result"], {})

                r_list = client.request("tools/list")
                tools = r_list["result"]["tools"]
                self.assertEqual({t["name"] for t in tools}, EXPECTED_TOOLS)
                for tool in tools:
                    self.assertEqual(tool["inputSchema"]["type"], "object")

                _, p_omit, err_omit = client.call_tool("wiki_validate", omit_arguments=True)
                self.assertFalse(err_omit)
                self.assertTrue(p_omit["ok"])

                _, p_null, err_null = client.call_tool("wiki_validate", arguments=None)
                self.assertFalse(err_null)
                self.assertTrue(p_null["ok"])

                self.assertEqual(client.send_raw_line("{bad json")["error"]["code"], -32700)
                self.assertEqual(client.send_raw_line('[{"jsonrpc":"2.0","id":1,"method":"ping"}]')["error"]["code"], -32600)
                self.assertEqual(client.request("nonexistent/method")["error"]["code"], -32601)
                r_ut, _, ut_err = client.call_tool("no_such_tool", {})
                self.assertTrue(ut_err)
                self.assertEqual(r_ut["error"]["code"], -32601)

                r_final = client.request("ping", req_id=99)
                self.assertEqual(r_final["id"], 99)
                self.assertEqual(client.close(), 0)

    def test_two_agent_concurrent_cas_conflict_and_merge_flow(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kura-e2e-cas-") as td:
            root = seed_synthetic_wiki(Path(td) / "wiki")
            with McpHttpClient(self.kura_bin, root) as agent_a, McpHttpClient(self.kura_bin, root) as agent_b:
                doc_v1 = make_note_md("e2e-shared", "Shared v1", "Initial line from Agent A.\n")
                _, w1, err1 = agent_a.call_tool("wiki_write", {"path": "notes/e2e-shared.md", "content": doc_v1})
                self.assertFalse(err1, msg=w1)
                self.assertEqual(w1["status"], "ok")
                self.assertTrue(w1["index_synced"])
                self.assertIn("notes/e2e-shared.md", (root / "index.md").read_text(encoding="utf-8"))

                doc_dup = make_note_md("e2e-shared", "Shared dup", "Overwrite attempt.\n")
                _, wdup, err_dup = agent_b.call_tool(
                    "wiki_write",
                    {"path": "notes/e2e-shared.md", "content": doc_dup, "expected_sha256": "new"},
                )
                self.assertTrue(err_dup)
                self.assertEqual(wdup["status"], "conflict")
                self.assertIn("-title: Shared v1", wdup["diff"])

                _, ra, ea = agent_a.call_tool("wiki_read", {"target": "e2e-shared"})
                _, rb, eb = agent_b.call_tool("wiki_read", {"target": "e2e-shared"})
                self.assertFalse(ea or eb)
                self.assertEqual(ra["sha256"], rb["sha256"])
                sha1 = ra["sha256"]

                doc_a2 = make_note_md("e2e-shared", "Shared v2 by A", "Agent A edit.\n")
                _, wa2, ea2 = agent_a.call_tool(
                    "wiki_write",
                    {"path": "notes/e2e-shared.md", "content": doc_a2, "expected_sha256": sha1},
                )
                self.assertFalse(ea2, msg=wa2)
                sha2 = wa2["new_sha256"]

                doc_b2 = make_note_md("e2e-shared", "Shared v2 by B", "Agent B edit.\n")
                _, wb2, eb2 = agent_b.call_tool(
                    "wiki_write",
                    {"path": "notes/e2e-shared.md", "content": doc_b2, "expected_sha256": sha1},
                )
                self.assertTrue(eb2)
                self.assertEqual(wb2["status"], "conflict")
                self.assertEqual(wb2["current_sha256"], sha2)
                self.assertIn("-title: Shared v2 by A", wb2["diff"])
                self.assertIn("+title: Shared v2 by B", wb2["diff"])
                self.assertEqual((root / "notes" / "e2e-shared.md").read_text(encoding="utf-8"), doc_a2)

                _, rb2, _ = agent_b.call_tool("wiki_read", {"target": "e2e-shared"})
                doc_merged = make_note_md("e2e-shared", "Shared v3 merged", "Agent A edit.\nAgent B merged edit.\n")
                _, wm, em = agent_b.call_tool(
                    "wiki_write",
                    {"path": "notes/e2e-shared.md", "content": doc_merged, "expected_sha256": rb2["sha256"]},
                )
                self.assertFalse(em, msg=wm)
                sha3 = wm["new_sha256"]

                _, ra3, _ = agent_a.call_tool("wiki_read", {"target": "e2e-shared"})
                self.assertEqual(ra3["sha256"], sha3)
                self.assertIn("Agent B merged edit.", ra3["content"])

    def test_mcp_prepublish_guardrails_and_dry_run(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kura-e2e-guard-") as td:
            root = seed_synthetic_wiki(Path(td) / "wiki")
            with McpHttpClient(self.kura_bin, root) as client:
                for bad_path in ("../escape.md", "/etc/passwd", "scripts/pwn.py"):
                    _, pw, ew = client.call_tool("wiki_write", {"path": bad_path, "content": "x\n"})
                    self.assertTrue(ew, msg=bad_path)
                    self.assertEqual(pw["status"], "invalid", msg=pw)

                dup_doc = make_entity_md(
                    "dup-wallet",
                    "Dup Wallet",
                    wallets=["0x1111111111111111111111111111111111111111"],
                )
                _, pw_dup, ew_dup = client.call_tool(
                    "wiki_write",
                    {"path": "markets/entities/dup-wallet.md", "content": dup_doc},
                )
                self.assertTrue(ew_dup)
                self.assertEqual(pw_dup["status"], "invalid")
                self.assertFalse((root / "markets" / "entities" / "dup-wallet.md").exists())

                sec_doc = make_note_md("secret-note", "Secret", make_synthetic_evm_secret() + "\n")
                _, pw_sec, ew_sec = client.call_tool("wiki_write", {"path": "notes/secret-note.md", "content": sec_doc})
                self.assertTrue(ew_sec)
                self.assertEqual(pw_sec["status"], "invalid")
                self.assertFalse((root / "notes" / "secret-note.md").exists())

                _, pi_sec, ei_sec = client.call_tool(
                    "wiki_inbox_drop",
                    {"slug": "bad-token", "content": make_synthetic_pat_secret() + "\n", "agent": "e2e"},
                )
                self.assertTrue(ei_sec)
                self.assertFalse(pi_sec["ok"])
                self.assertEqual(list((root / "inbox").glob("*.md")), [])

                dry_doc = make_note_md("dry-run-note", "Dry Run", "Never persisted.\n")
                _, pw_dry, ew_dry = client.call_tool(
                    "wiki_write",
                    {"path": "notes/dry-run-note.md", "content": dry_doc, "dry_run": True},
                )
                self.assertFalse(ew_dry, msg=pw_dry)
                self.assertEqual(pw_dry["status"], "ok")
                self.assertIn("+title: Dry Run", pw_dry["diff"])
                self.assertFalse((root / "notes" / "dry-run-note.md").exists())

    def test_parallel_os_process_inbox_storm_and_cas_flock_race(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kura-e2e-race-") as td:
            base = Path(td)
            root = seed_synthetic_wiki(base / "wiki")
            payloads = base / "payloads"
            payloads.mkdir()

            n_inbox = 8
            inbox_items: list[tuple[int, Path, str]] = []
            for i in range(n_inbox):
                text = f"payload-number-{i}-unique\n"
                fp = payloads / f"inbox-{i}.md"
                fp.write_text(text, encoding="utf-8")
                inbox_items.append((i, fp, text))

            inbox_barrier = threading.Barrier(n_inbox)

            def _drop(item: tuple[int, Path, str]) -> tuple[str, str]:
                idx, fp, text = item
                inbox_barrier.wait(timeout=10.0)
                res = run_cmd([
                    str(self.kura_bin),
                    "inbox",
                    "same-slug",
                    "--agent",
                    "racer",
                    "--file",
                    str(fp),
                    "--root",
                    str(root),
                ])
                self.assertEqual(res.returncode, 0, msg=f"drop {idx}: {res.stdout}{res.stderr}")
                return res.stdout.strip().split()[1], text

            with concurrent.futures.ThreadPoolExecutor(max_workers=n_inbox) as pool:
                dropped = list(pool.map(_drop, inbox_items))
            self.assertEqual(len({d[0] for d in dropped}), n_inbox)
            for rel, expected in dropped:
                self.assertEqual((root / rel).read_text(encoding="utf-8"), expected)

            seed_fp = payloads / "race-seed.md"
            seed_fp.write_text(make_note_md("race", "Race v1", "Seed.\n"), encoding="utf-8")
            self.assertEqual(run_cmd([str(self.kura_bin), "write", "notes/race.md", "--file", str(seed_fp), "--root", str(root)]).returncode, 0)
            self.assertTrue((root / ".cache" / "kura-write.lock").exists())
            sha1 = json.loads(run_cmd([str(self.kura_bin), "read", "race", "--root", str(root), "--json"]).stdout)["sha256"]

            n_racers = 6
            racer_items: list[tuple[int, Path, str]] = []
            for i in range(n_racers):
                doc = make_note_md("race", f"Race winner {i}", f"Winner body {i}.\n")
                fp = payloads / f"race-{i}.md"
                fp.write_text(doc, encoding="utf-8")
                racer_items.append((i, fp, doc))

            race_barrier = threading.Barrier(n_racers)

            def _race(item: tuple[int, Path, str]) -> tuple[int, int, str]:
                idx, fp, doc = item
                race_barrier.wait(timeout=10.0)
                res = run_cmd([
                    str(self.kura_bin),
                    "write",
                    "notes/race.md",
                    "--expected-sha256",
                    sha1,
                    "--file",
                    str(fp),
                    "--root",
                    str(root),
                ])
                return idx, res.returncode, doc

            with concurrent.futures.ThreadPoolExecutor(max_workers=n_racers) as pool:
                outcomes = list(pool.map(_race, racer_items))
            winners = [o for o in outcomes if o[1] == 0]
            conflicts = [o for o in outcomes if o[1] == 3]
            self.assertEqual(len(winners), 1, msg=[(o[0], o[1]) for o in outcomes])
            self.assertEqual(len(conflicts), n_racers - 1, msg=[(o[0], o[1]) for o in outcomes])
            self.assertEqual(sha256_bytes((root / "notes" / "race.md").read_bytes()), sha256_bytes(winners[0][2].encode("utf-8")))

    def test_cli_lifecycle_search_and_readonly_fallback(self) -> None:
        v = run_cmd([str(self.kura_bin), "--version"])
        self.assertEqual(v.returncode, 0)
        self.assertEqual(v.stdout.strip(), "kura 0.4.0")

        with tempfile.TemporaryDirectory(prefix="kura-e2e-cli-") as td:
            root = seed_synthetic_wiki(Path(td) / "wiki")
            self.assertEqual(run_cmd([str(self.kura_bin), "validate", "--root", str(root), "--strict-graph"]).returncode, 0)
            m = run_cmd([str(self.kura_bin), "maintain", "--root", str(root), "--optimize", "--json"])
            self.assertEqual(m.returncode, 0, msg=m.stderr)
            mdata = json.loads(m.stdout)
            self.assertTrue(mdata["ok"])
            self.assertEqual(mdata["index_sync"]["mode"], "disk")
            self.assertTrue((root / ".cache" / "kura.sqlite").exists())

            q_alias = json.loads(run_cmd([str(self.kura_bin), "search", "松风", "--root", str(root), "--json"]).stdout)
            self.assertEqual(q_alias["results"][0]["id"], "alpha-trader")
            q_wallet = json.loads(run_cmd([str(self.kura_bin), "search", "0x1111111111111111111111111111111111111111", "--root", str(root), "--json"]).stdout)
            self.assertEqual(q_wallet["results"][0]["id"], "alpha-trader")
            q_date = json.loads(run_cmd([str(self.kura_bin), "search", YESTERDAY, "--root", str(root), "--json"]).stdout)
            self.assertEqual(q_date["results"][0]["id"], f"{YESTERDAY}-sample-case")
            q_neg = json.loads(run_cmd([str(self.kura_bin), "search", "kubernetes ingress nginx tls", "--root", str(root), "--json"]).stdout)
            self.assertEqual(q_neg["results"], [])

        if not (hasattr(os, "geteuid") and os.geteuid() == 0):
            with tempfile.TemporaryDirectory(prefix="kura-e2e-ro-") as td:
                ro_root = seed_synthetic_wiki(Path(td) / "wiki")
                os.chmod(ro_root, 0o555)
                try:
                    res = run_cmd([str(self.kura_bin), "search", "松风", "--root", str(ro_root), "--json"])
                finally:
                    os.chmod(ro_root, 0o755)
                self.assertEqual(res.returncode, 0, msg=res.stdout + res.stderr)
                payload = json.loads(res.stdout)
                self.assertEqual(payload["index"]["mode"], "memory")
                self.assertEqual(payload["results"][0]["id"], "alpha-trader")
                self.assertFalse((ro_root / ".cache").exists())

    def test_maintain_write_report_and_timer_render(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kura-e2e-timer-") as td:
            base = Path(td)
            root = seed_synthetic_wiki(base / "wiki")
            m = run_cmd([str(self.kura_bin), "maintain", "--root", str(root), "--optimize", "--write-report", "--json"])
            self.assertEqual(m.returncode, 0, msg=m.stdout + m.stderr)
            mdata = json.loads(m.stdout)
            fp = mdata["fingerprint"]
            self.assertEqual(len(fp), 16)
            latest_md = root / ".cache" / "kura-maintenance-latest.md"
            latest_json = root / ".cache" / "kura-maintenance-latest.json"
            hist_md = root / ".cache" / "maintenance" / f"kura-{mdata['as_of']}.md"
            hist_json = root / ".cache" / "maintenance" / f"kura-{mdata['as_of']}.json"
            for p in (latest_md, latest_json, hist_md, hist_json):
                self.assertTrue(p.is_file(), msg=f"missing {p}")
            self.assertIn(fp, latest_md.read_text(encoding="utf-8"))
            self.assertEqual(json.loads(latest_json.read_text(encoding="utf-8"))["fingerprint"], fp)

            out_dir = base / "units"
            tr = run_cmd([
                str(self.kura_bin),
                "timer",
                "render",
                "--root",
                str(root),
                "--bin",
                str(self.kura_bin),
                "--name",
                "sample",
                "--out-dir",
                str(out_dir),
            ])
            self.assertEqual(tr.returncode, 0, msg=tr.stdout + tr.stderr)
            svc = (out_dir / "kura-maintain-sample.service").read_text(encoding="utf-8")
            tmr = (out_dir / "kura-maintain-sample.timer").read_text(encoding="utf-8")
            self.assertIn("--write-report", svc)
            self.assertIn(f"WorkingDirectory={root}", svc)
            self.assertIn("OnCalendar=*-*-* 04:00:00", tmr)
            if shutil.which("systemd-analyze"):
                ver = run_cmd([
                    "systemd-analyze",
                    "--user",
                    "verify",
                    str(out_dir / "kura-maintain-sample.service"),
                    str(out_dir / "kura-maintain-sample.timer"),
                ])
                self.assertEqual(ver.returncode, 0, msg=ver.stdout + ver.stderr)

            bad = run_cmd([str(self.kura_bin), "timer", "render", "--root", str(root), "--name", "Bad_Name"])
            self.assertNotEqual(bad.returncode, 0)

    def test_curated_index_md_is_preserved_by_wiki_write(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kura-e2e-curated-") as td:
            root = seed_synthetic_wiki(Path(td) / "wiki")
            curated = (
                f"---\nid: index\ntitle: Curated Index\nkind: index\ndomain: root\nupdated: {TODAY}\n---\n\n"
                "# Hand Curated Index\n\nCustom section prose that must never be clobbered.\n\n"
                "- [Alpha Trader](markets/entities/alpha-trader.md)\n"
                "- [Beta Trader](markets/entities/beta-trader.md)\n"
                "- [Order Queue Concept](markets/concepts/order-queue.md)\n"
                f"- [Sample Case](markets/cases/{YESTERDAY}-sample-case.md)\n"
            )
            (root / "index.md").write_text(curated, encoding="utf-8")
            with McpHttpClient(self.kura_bin, root) as client:
                doc = make_note_md("curated-check", "Curated Check", "Preserves index.\n")
                _, w, w_err = client.call_tool("wiki_write", {"path": "notes/curated-check.md", "content": doc})
                self.assertFalse(w_err, msg=w)
                self.assertEqual(w["status"], "ok")
                self.assertFalse(w["index_synced"])
                self.assertEqual((root / "index.md").read_text(encoding="utf-8"), curated)

                _, sy, sy_err = client.call_tool("wiki_sync_index", {"check_index_md": False})
                self.assertFalse(sy_err, msg=sy)
                self.assertFalse(sy["index_md_in_sync"])
                self.assertIn("notes/curated-check.md", sy["index_md_diff"])
                self.assertEqual((root / "index.md").read_text(encoding="utf-8"), curated)

    def test_mcp_http_session_cache_reuse(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kura-e2e-http-cache-") as td:
            root = seed_synthetic_wiki(Path(td) / "wiki")
            with McpHttpClient(self.kura_bin, root) as client:
                client.request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}})
                client.notify("notifications/initialized")
                _, r1, e1 = client.call_tool("wiki_search", {"query": "松风"})
                self.assertFalse(e1)
                self.assertEqual(r1["index"]["mode"], "disk")
                self.assertGreater(r1["index"]["indexed"], 0)
                self.assertEqual(r1["results"][0]["id"], "alpha-trader")

                _, r2, e2 = client.call_tool("wiki_search", {"query": "松风"})
                self.assertFalse(e2)
                self.assertEqual(r2["index"]["mode"], "disk")
                self.assertEqual(r2["index"]["indexed"], 0)
                self.assertEqual(r2["results"][0]["id"], "alpha-trader")

    def test_optional_external_parity_root(self) -> None:
        parity_raw = os.environ.get("KURA_PARITY_ROOT", "").strip()
        if not parity_raw:
            self.skipTest("set KURA_PARITY_ROOT to run optional cross-repo Tier 1 evaluation")
        parity_root = Path(parity_raw)
        no_tel_env = {**os.environ, "KURA_NO_TELEMETRY": "1"}
        val = run_cmd([str(self.kura_bin), "validate", "--root", str(parity_root), "--strict-graph"], env=no_tel_env)
        self.assertEqual(val.returncode, 0, msg=val.stdout + val.stderr)
        eval_data = json.loads((parity_root / "tests" / "retrieval_eval.json").read_text(encoding="utf-8"))
        pos_total = pos_r1 = pos_r3 = 0
        mrr_sum = 0.0
        multi_total = multi_pass = 0
        neg_total = neg_pass = 0
        for q in eval_data["queries"]:
            kr = run_cmd([str(self.kura_bin), "search", q["query"], "--root", str(parity_root), "--top", "5", "--no-cache", "--json"], env=no_tel_env)
            self.assertEqual(kr.returncode, 0, msg=f"{q['id']}: {kr.stderr}")
            k_ids = [h["id"] for h in json.loads(kr.stdout)["results"]]
            if q["kind"] == "positive":
                pos_total += 1
                exp = q["expected_top1"]
                if k_ids and k_ids[0] == exp:
                    pos_r1 += 1
                if exp in k_ids[:3]:
                    pos_r3 += 1
                if exp in k_ids[:5]:
                    mrr_sum += 1.0 / (k_ids.index(exp) + 1)
            elif q["kind"] == "multi_entity_top3":
                multi_total += 1
                if all(e in k_ids[:3] for e in q["expected_in_top3"]):
                    multi_pass += 1
            elif q["kind"] == "negative":
                neg_total += 1
                if not k_ids:
                    neg_pass += 1
        self.assertGreaterEqual(pos_r1 / pos_total, 0.90)
        self.assertGreaterEqual(pos_r3 / pos_total, 0.97)
        self.assertGreaterEqual(mrr_sum / pos_total, 0.93)
        self.assertGreaterEqual(multi_pass / multi_total, 0.90)
        self.assertGreaterEqual(neg_pass / neg_total, 0.95)


if __name__ == "__main__":
    unittest.main()
