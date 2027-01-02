"""E2E tests for M4-A lexical stemming, compound splitting, entity ranking, abstention, and live serve freshness."""

from __future__ import annotations

import json
import re
import signal
import subprocess
import tempfile
import urllib.error
import urllib.request
import unittest
from pathlib import Path

from e2e_helpers import (
    McpHttpClient,
    make_entity_md,
    make_note_md,
    resolve_kura_bin,
    run_cmd,
    seed_synthetic_wiki,
)


def _http_json(url: str, *, method: str = "GET", payload: dict | None = None) -> tuple[int, dict]:
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if payload is not None else {}
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10.0) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def _spawn_serve(bin_path: Path, root: Path) -> tuple[subprocess.Popen[str], str]:
    proc = subprocess.Popen(
        [str(bin_path), "serve", "--root", str(root), "--host", "127.0.0.1", "--port", "0"],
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
        raise AssertionError(f"failed to start kura serve: {line!r} {rest!r}")
    return proc, f"http://{m.group(1)}:{m.group(2)}"


class TestKuraRankingAndFreshness(unittest.TestCase):
    kura_bin: Path

    @classmethod
    def setUpClass(cls) -> None:
        cls.kura_bin = resolve_kura_bin()

    def test_stemming_compound_tokens_and_min_score_modes(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kura-e2e-lex-") as td:
            root = seed_synthetic_wiki(Path(td) / "wiki")
            notes = [
                make_note_md(
                    "vaccine-study",
                    "Vaccine Immunization Studies",
                    "Randomized clinical trials evaluated neutralizing antibodies and queue-jumping mechanics.\n",
                    tags=["immunology", "clinical"],
                ),
                make_note_md(
                    "order-flow-note",
                    "Order Flow Microstructure",
                    "Tracks order_flow signals and priority_fee payments across L2 blocks.\n",
                    tags=["microstructure"],
                ),
                make_note_md(
                    "alpha-weather",
                    "Weather Signal Notes",
                    "Alpha weather analysis without fee schedules.\n",
                    tags=["alpha", "weather"],
                ),
            ]
            for nid, txt in zip(["vaccine-study", "order-flow-note", "alpha-weather"], notes):
                (root / "notes" / f"{nid}.md").write_text(txt, encoding="utf-8")

            # Inflection + compound splitting
            r_stem = json.loads(run_cmd([str(self.kura_bin), "search", "vaccinating antibody study", "--root", str(root), "--json"]).stdout)
            self.assertEqual(r_stem["results"][0]["id"], "vaccine-study")

            r_comp = json.loads(run_cmd([str(self.kura_bin), "search", "queue jumping", "--root", str(root), "--json"]).stdout)
            self.assertEqual(r_comp["results"][0]["id"], "vaccine-study")

            r_under = json.loads(run_cmd([str(self.kura_bin), "search", "priority fee", "--root", str(root), "--json"]).stdout)
            self.assertEqual(r_under["results"][0]["id"], "order-flow-note")

            # min_score=0.0 returns partial-coverage top-K candidates, while default min_score abstains.
            r_abs = json.loads(run_cmd([str(self.kura_bin), "search", "alpha weather quantum topology", "--root", str(root), "--json"]).stdout)
            self.assertEqual(r_abs["results"], [])
            r_ir = json.loads(run_cmd([str(self.kura_bin), "search", "alpha weather quantum topology", "--root", str(root), "--min-score", "0.0", "--json"]).stdout)
            self.assertTrue(len(r_ir["results"]) >= 1)
            self.assertEqual(r_ir["results"][0]["id"], "alpha-weather")

    def test_entity_definition_alignment_beats_case_prose(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kura-e2e-ent-") as td:
            root = seed_synthetic_wiki(Path(td) / "wiki")
            ent_wallet = "0x9999999999999999999999999999999999999999"
            ent_md = (
                "---\n"
                "id: delta-follower\n"
                "title: Delta Follower Bot\n"
                "kind: entity\n"
                "domain: markets\n"
                "status: active\n"
                "confidence: medium\n"
                "observed_at: 2026-12-25\n"
                "updated: 2026-12-25\n"
                "tags: [alpha, weather, bot]\n"
                "aliases: [DeltaBot, DeltaFollower]\n"
                f"wallets:\n  - {ent_wallet}\n"
                "---\n\n"
                "Small weather market copy-trading follower tracking alpha-trader.\n"
            )
            case_md = (
                "---\n"
                "id: 2026-12-25-weather-case\n"
                "title: Weather Copy Trading Case Study\n"
                "kind: case\n"
                "domain: markets\n"
                "status: active\n"
                "confidence: high\n"
                "event_date: 2026-12-25\n"
                "observed_at: 2026-12-25\n"
                "updated: 2026-12-25\n"
                "tags: [alpha, weather, case]\n"
                f"wallets:\n  - {ent_wallet}\n"
                "---\n\n"
                "Detailed weather market copy-trading case study mentioning weather market copy-trading follower DeltaBot.\n"
            )
            (root / "markets" / "entities" / "delta-follower.md").write_text(ent_md, encoding="utf-8")
            (root / "markets" / "cases" / "2026-12-25-weather-case.md").write_text(case_md, encoding="utf-8")

            r_w = json.loads(run_cmd([str(self.kura_bin), "search", ent_wallet, "--root", str(root), "--json"]).stdout)
            self.assertEqual(r_w["results"][0]["id"], "delta-follower")

            r_p = json.loads(run_cmd([str(self.kura_bin), "search", "DeltaBot weather market copy-trading follower", "--root", str(root), "--json"]).stdout)
            self.assertEqual(r_p["results"][0]["id"], "delta-follower")

    def test_cross_lingual_cjk_mixed_l1_memory_search(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kura-e2e-l1-") as td:
            root = seed_synthetic_wiki(Path(td) / "wiki")
            for idx in range(10):
                run_cmd([
                    str(self.kura_bin), "memory", "save", "--root", str(root),
                    "--scope", "global", "--kind", "fact", "--force",
                    "--text", f"Filler memory entry number {idx} about routine build checks.",
                ])
            sv = json.loads(run_cmd([
                str(self.kura_bin), "memory", "save", "--root", str(root),
                "--scope", "global", "--kind", "rule", "--force", "--json",
                "--text", "Never execute kani or cbmc on this container host due to memory spikes.",
            ]).stdout)
            target_id = sv["id"]
            res = json.loads(run_cmd([
                str(self.kura_bin), "memory", "search", "为什么不能在宿主机运行 kani 或 cbmc",
                "--root", str(root), "--json",
            ]).stdout)
            self.assertTrue(len(res["results"]) >= 1)
            self.assertEqual(res["results"][0]["id"], target_id)

    def test_serve_live_external_edits_and_cli_writes_visible_immediately(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kura-e2e-live-") as td:
            root = seed_synthetic_wiki(Path(td) / "wiki")
            # Warm initial index before starting kura serve.
            self.assertEqual(run_cmd([str(self.kura_bin), "sync-index", "--root", str(root)]).returncode, 0)
            proc, base = _spawn_serve(self.kura_bin, root)
            try:
                # 1. Warm cached query on unchanged corpus.
                st, data = _http_json(f"{base}/api/search?q=alpha&top=5")
                self.assertEqual(st, 200)
                self.assertTrue(len(data["results"]) >= 1)

                # 2. External in-place file edit to existing domain page.
                target_note = root / "notes" / "live-edit.md"
                target_note.write_text(make_note_md("live-edit", "Live Edit Note", "InitialSignalAlpha body.\n"), encoding="utf-8")
                st, d1 = _http_json(f"{base}/api/search?q=InitialSignalAlpha&top=5")
                self.assertEqual(st, 200)
                self.assertEqual([h["id"] for h in d1["results"]], ["live-edit"])

                target_note.write_text(make_note_md("live-edit", "Live Edit Note", "UpdatedSignalOmega body.\n"), encoding="utf-8")
                st, d2 = _http_json(f"{base}/api/search?q=UpdatedSignalOmega&top=5")
                self.assertEqual(st, 200)
                self.assertEqual([h["id"] for h in d2["results"]], ["live-edit"])
                st, d_old = _http_json(f"{base}/api/search?q=InitialSignalAlpha&top=5")
                self.assertEqual(d_old["results"], [])

                # 3. External subdirectory page creation via CLI write (updates both disk and kura.sqlite).
                draft = Path(td) / "sub.md"
                draft.write_text(make_note_md("sub-fresh", "Subdirectory Fresh", "UniqueSubdirQuasar token.\n"), encoding="utf-8")
                self.assertEqual(run_cmd([str(self.kura_bin), "write", "notes/sub/sub-fresh.md", "--file", str(draft), "--root", str(root)]).returncode, 0)
                st, d_sub = _http_json(f"{base}/api/search?q=UniqueSubdirQuasar&top=5")
                self.assertEqual(st, 200)
                self.assertEqual([h["id"] for h in d_sub["results"]], ["sub-fresh"])

                # 4. External CLI memory save visible immediately via /api/memory/search and /api/recall.
                mem_sv = json.loads(run_cmd([
                    str(self.kura_bin), "memory", "save", "--root", str(root),
                    "--scope", "global", "--kind", "fact", "--force", "--json",
                    "--text", "ExternalCliNebulaToken remembered from CLI while server runs.",
                ]).stdout)
                self.assertEqual(mem_sv["status"], "ok")
                st, m_res = _http_json(f"{base}/api/memory/search", method="POST", payload={"query": "ExternalCliNebulaToken", "top": 5})
                self.assertEqual(st, 200)
                self.assertEqual([h["id"] for h in m_res["results"]], [mem_sv["id"]])

                st, rec_res = _http_json(f"{base}/api/recall", method="POST", payload={"query": "ExternalCliNebulaToken"})
                self.assertEqual(st, 200)
                self.assertEqual([h["id"] for h in rec_res["memories"]], [mem_sv["id"]])
            finally:
                proc.send_signal(signal.SIGTERM)
                self.assertEqual(proc.wait(timeout=5.0), 0)

    def test_active_only_excludes_draft_wiki_pages(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kura-e2e-draft-") as td:
            root = seed_synthetic_wiki(Path(td) / "wiki")
            draft_md = (
                "---\n"
                "id: draft-only-page\n"
                "title: Draft Only Page\n"
                "kind: note\n"
                "domain: notes\n"
                "status: draft\n"
                "confidence: low\n"
                "updated: 2026-12-25\n"
                "tags: [draftonly]\n"
                "---\n\n"
                "UniqueDraftSentinelToken inside draft page.\n"
            )
            (root / "notes" / "draft-only-page.md").write_text(draft_md, encoding="utf-8")

            r_all = json.loads(run_cmd([
                str(self.kura_bin), "search", "UniqueDraftSentinelToken",
                "--root", str(root), "--min-score", "0.0", "--json",
            ]).stdout)
            self.assertEqual([h["id"] for h in r_all["results"]], ["draft-only-page"])

            r_active = json.loads(run_cmd([
                str(self.kura_bin), "search", "UniqueDraftSentinelToken",
                "--root", str(root), "--active-only", "--min-score", "0.0", "--json",
            ]).stdout)
            self.assertEqual(r_active["results"], [])

            rec = json.loads(run_cmd([
                str(self.kura_bin), "recall", "UniqueDraftSentinelToken",
                "--root", str(root), "--json",
            ]).stdout)
            self.assertEqual(rec["wiki_hits"], [])

    def test_recall_strictly_enforces_small_budget_bytes(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kura-e2e-budget-") as td:
            root = seed_synthetic_wiki(Path(td) / "wiki")
            sv = json.loads(run_cmd([
                str(self.kura_bin), "memory", "save", "--root", str(root),
                "--scope", "global", "--kind", "fact", "--force", "--json",
                "--text", "BudgetCapSentinelAlpha long fact exceeding fifty bytes easily.",
            ]).stdout)
            self.assertEqual(sv["status"], "ok")

            rec = json.loads(run_cmd([
                str(self.kura_bin), "recall", "BudgetCapSentinelAlpha",
                "--root", str(root), "--budget", "1", "--json",
            ]).stdout)
            self.assertEqual(rec["budget_bytes"], 1)
            self.assertLessEqual(rec["used_bytes"], 1)
            self.assertTrue(rec["truncated"])
            self.assertEqual(rec["memories"], [])

    def test_search_mode_strict_vs_recall_and_invalid_validation(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kura-e2e-mode-") as td:
            root = seed_synthetic_wiki(Path(td) / "wiki")
            (root / "notes" / "alpha-weather.md").write_text(
                make_note_md("alpha-weather", "Weather Signal Notes", "Alpha weather forecasting notes.\n", tags=["alpha", "weather"]),
                encoding="utf-8",
            )
            mem_sv = json.loads(run_cmd([
                str(self.kura_bin), "memory", "save", "--root", str(root),
                "--scope", "global", "--kind", "fact", "--force", "--json",
                "--text", "Alpha weather forecasting calibration guideline.",
            ]).stdout)
            mid = mem_sv["id"]
            q_partial = "alpha quantum topology cosmology"

            # CLI: strict abstains, recall surfaces partial matches, invalid mode exits 2.
            for subcmd, extra, key in (
                (["search", q_partial], [], "results"),
                (["memory", "search", q_partial], [], "results"),
                (["recall", q_partial], ["--budget", "4096"], "memories"),
            ):
                r_st = run_cmd([str(self.kura_bin), *subcmd, "--root", str(root), "--mode", "strict", *extra, "--json"])
                self.assertEqual(r_st.returncode, 0, r_st.stderr)
                self.assertEqual(json.loads(r_st.stdout)[key], [])

                r_rc = run_cmd([str(self.kura_bin), *subcmd, "--root", str(root), "--mode", "recall", *extra, "--json"])
                self.assertEqual(r_rc.returncode, 0, r_rc.stderr)
                self.assertGreaterEqual(len(json.loads(r_rc.stdout)[key]), 1)

                r_bad = run_cmd([str(self.kura_bin), *subcmd, "--root", str(root), "--mode", "bogus", *extra, "--json"])
                self.assertEqual(r_bad.returncode, 2)

            # HTTP: strict vs recall + 400 on invalid mode.
            proc, base = _spawn_serve(self.kura_bin, root)
            try:
                q_enc = q_partial.replace(" ", "+")
                st, d_st = _http_json(f"{base}/api/search?q={q_enc}&mode=strict")
                self.assertEqual((st, d_st["results"]), (200, []))
                st, d_rc = _http_json(f"{base}/api/search?q={q_enc}&mode=recall")
                self.assertEqual(st, 200)
                self.assertEqual(d_rc["results"][0]["id"], "alpha-weather")
                st, _ = _http_json(f"{base}/api/search?q={q_enc}&mode=bogus")
                self.assertEqual(st, 400)

                st, m_st = _http_json(f"{base}/api/memory/search", method="POST", payload={"query": q_partial, "mode": "strict"})
                self.assertEqual((st, m_st["results"]), (200, []))
                st, m_rc = _http_json(f"{base}/api/memory/search", method="POST", payload={"query": q_partial, "mode": "recall"})
                self.assertEqual(st, 200)
                self.assertEqual(m_rc["results"][0]["id"], mid)
                st, _ = _http_json(f"{base}/api/memory/search", method="POST", payload={"query": q_partial, "mode": "bogus"})
                self.assertEqual(st, 400)

                st, rec_st = _http_json(f"{base}/api/recall", method="POST", payload={"query": q_partial, "mode": "strict"})
                self.assertEqual((st, rec_st["memories"], rec_st["wiki_hits"]), (200, [], []))
                st, rec_rc = _http_json(f"{base}/api/recall", method="POST", payload={"query": q_partial, "mode": "recall"})
                self.assertEqual(st, 200)
                self.assertGreaterEqual(len(rec_rc["memories"]), 1)
                self.assertGreaterEqual(len(rec_rc["wiki_hits"]), 1)
                st, _ = _http_json(f"{base}/api/recall", method="POST", payload={"query": q_partial, "mode": "bogus"})
                self.assertEqual(st, 400)
            finally:
                proc.send_signal(signal.SIGTERM)
                self.assertEqual(proc.wait(timeout=5.0), 0)

            # Streamable HTTP MCP: strict vs recall + -32602 on invalid mode.
            with McpHttpClient(self.kura_bin, root) as client:
                client.request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}})
                client.notify("notifications/initialized")
                for tool, k in (("wiki_search", "results"), ("memory_search", "results"), ("kura_recall", "memories")):
                    _, r_s, e_s = client.call_tool(tool, {"query": q_partial, "mode": "strict"})
                    self.assertFalse(e_s, r_s)
                    self.assertEqual(r_s[k], [])
                    if tool == "kura_recall":
                        self.assertEqual((r_s.get("next_action") or {}).get("kind"), "retry_recall")
                    if tool == "memory_search":
                        self.assertTrue(any("mode=\"recall\"" in w for w in r_s.get("warnings", [])), r_s)
                    _, r_r, e_r = client.call_tool(tool, {"query": q_partial, "mode": "recall"})
                    self.assertFalse(e_r, r_r)
                    self.assertGreaterEqual(len(r_r[k]), 1)
                    if tool in ("memory_search", "kura_recall"):
                        _, r_def, e_def = client.call_tool(tool, {"query": q_partial})
                        self.assertFalse(e_def, r_def)
                        self.assertGreaterEqual(len(r_def[k]), 1)
                        self.assertTrue(any("fell back to recall mode" in w for w in r_def.get("warnings", [])), r_def)
                    raw_bad, err_bad, is_err = client.call_tool(tool, {"query": q_partial, "mode": "bogus"})
                    self.assertTrue(is_err, raw_bad)
                    self.assertEqual(err_bad.get("code"), -32602)

    def test_partial_strict_recall_backfills_only_in_default_mode(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kura-e2e-backfill-") as tmp:
            root = seed_synthetic_wiki(Path(tmp) / "wiki")
            (root / "notes" / "proxy-notes.md").write_text(
                make_note_md(
                    "proxy-notes",
                    "Proxy Notes",
                    "Proxy routing overview without keepalive word.\n",
                    tags=["proxy", "architecture"],
                ),
                encoding="utf-8",
            )
            mem = run_cmd([
                str(self.kura_bin), "memory", "save", "--root", str(root),
                "--scope", "global", "--kind", "fact", "--force", "--json",
                "--text", "architecture proxy keepalive compact recall invariant",
            ])
            self.assertEqual(mem.returncode, 0, mem.stderr)
            q_mix = "architecture proxy keepalive compact recall"
            with McpHttpClient(self.kura_bin, root) as client:
                client.request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}})
                client.notify("notifications/initialized")
                _, r_strict, e_strict = client.call_tool("kura_recall", {"query": q_mix, "mode": "strict"})
                self.assertFalse(e_strict, r_strict)
                self.assertEqual(len(r_strict["memories"]), 1)
                self.assertEqual(len(r_strict["wiki_hits"]), 0)
                self.assertIsNone(r_strict.get("next_action"))

                _, r_def, e_def = client.call_tool("kura_recall", {"query": q_mix})
                self.assertFalse(e_def, r_def)
                self.assertEqual(len(r_def["memories"]), 1)
                self.assertGreaterEqual(len(r_def["wiki_hits"]), 1)
                self.assertTrue(any("partially matched; backfilled" in w for w in r_def.get("warnings", [])), r_def)


if __name__ == "__main__":
    unittest.main()
