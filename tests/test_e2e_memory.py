"""End-to-end tests for L1 scoped memories, promote, recall, and hygiene across CLI, MCP, and HTTP."""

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
    make_note_md,
    make_synthetic_pat_secret,
    resolve_kura_bin,
    run_cmd,
    seed_synthetic_wiki,
)


def _http_json(
    url: str,
    *,
    method: str = "GET",
    payload: dict[str, object] | None = None,
) -> tuple[int, dict[str, object]]:
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if payload is not None else {}
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10.0) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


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


class TestKuraMemoryE2E(unittest.TestCase):
    kura_bin: Path

    @classmethod
    def setUpClass(cls) -> None:
        cls.kura_bin = resolve_kura_bin()

    def test_cli_scope_isolation_guards_promote_recall_and_hygiene(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kura-e2e-mem-cli-") as td:
            root = seed_synthetic_wiki(Path(td) / "wiki")

            # Global rule + quote/backslash why round-trip.
            r_glob = run_cmd([
                str(self.kura_bin), "memory", "save", "--root", str(root),
                "--scope", "global", "--kind", "rule",
                "--tags", "safety,container",
                "--why", 'User said "never OOM" on C:\\box',
                "--text", "Avoid memory-heavy model checkers inside LXC containers.",
                "--json",
            ])
            self.assertEqual(r_glob.returncode, 0, r_glob.stderr)
            glob_saved = json.loads(r_glob.stdout)
            self.assertEqual(glob_saved["status"], "ok")

            r_read = run_cmd([
                str(self.kura_bin), "memory", "read", glob_saved["id"],
                "--root", str(root), "--json",
            ])
            self.assertEqual(r_read.returncode, 0, r_read.stderr)
            self.assertEqual(json.loads(r_read.stdout)["memory"]["why"], 'User said "never OOM" on C:\\box')

            # Project-scoped save using git URL normalizes to github.com/acme/repo-a.
            r_pa = run_cmd([
                str(self.kura_bin), "memory", "save", "--root", str(root),
                "--scope", "project:https://github.com/acme/repo-a.git", "--kind", "procedure",
                "--tags", "merge,ci",
                "--text", "Use squash auto-merge queue for repo-a pull requests.",
                "--json",
            ])
            self.assertEqual(r_pa.returncode, 0, r_pa.stderr)
            pa_saved = json.loads(r_pa.stdout)

            # Local directory scope normalization check.
            r_dir = run_cmd([
                str(self.kura_bin), "memory", "save", "--root", str(root),
                "--scope", "project:/tmp/foo/", "--kind", "fact",
                "--text", "Local scratch directory holds temporary replay outputs.",
                "--json",
            ])
            self.assertEqual(r_dir.returncode, 0, r_dir.stderr)
            r_dir_read = run_cmd([
                str(self.kura_bin), "memory", "read", json.loads(r_dir.stdout)["id"],
                "--root", str(root), "--json",
            ])
            self.assertEqual(json.loads(r_dir_read.stdout)["memory"]["scope"], "project:dir:/tmp/foo")

            # Scope isolation: repo-a sees procedure + global; repo-b sees 0 hits for repo-a query.
            r_sa = run_cmd([
                str(self.kura_bin), "memory", "search", "auto-merge queue",
                "--root", str(root), "--project", "github.com/acme/repo-a", "--json",
            ])
            self.assertEqual(r_sa.returncode, 0, r_sa.stderr)
            self.assertEqual(len(json.loads(r_sa.stdout)["results"]), 1)

            r_sb = run_cmd([
                str(self.kura_bin), "memory", "search", "auto-merge queue",
                "--root", str(root), "--project", "github.com/acme/repo-b", "--json",
            ])
            self.assertEqual(r_sb.returncode, 0, r_sb.stderr)
            self.assertEqual(json.loads(r_sb.stdout)["results"], [])

            # repo-b still inherits global memories.
            r_sg = run_cmd([
                str(self.kura_bin), "memory", "search", "memory-heavy LXC",
                "--root", str(root), "--project", "github.com/acme/repo-b", "--json",
            ])
            self.assertEqual(r_sg.returncode, 0, r_sg.stderr)
            self.assertEqual(len(json.loads(r_sg.stdout)["results"]), 1)

            # Negative abstention.
            r_abs = run_cmd([
                str(self.kura_bin), "memory", "search", "nonexistent xyzzy foobar",
                "--root", str(root), "--json",
            ])
            self.assertEqual(r_abs.returncode, 0, r_abs.stderr)
            self.assertEqual(json.loads(r_abs.stdout)["results"], [])

            # Write-time similarity dedup and --force override.
            r_dup = run_cmd([
                str(self.kura_bin), "memory", "save", "--root", str(root),
                "--scope", "global", "--kind", "rule",
                "--text", "Avoid memory-heavy model checkers inside LXC containers!",
                "--json",
            ])
            self.assertNotEqual(r_dup.returncode, 0)
            self.assertEqual(json.loads(r_dup.stdout)["status"], "similar_exists")

            r_force = run_cmd([
                str(self.kura_bin), "memory", "save", "--root", str(root),
                "--scope", "global", "--kind", "rule", "--force",
                "--text", "Avoid memory-heavy model checkers inside LXC containers!",
                "--json",
            ])
            self.assertEqual(r_force.returncode, 0, r_force.stderr)
            dup_id = json.loads(r_force.stdout)["id"]

            # Secret rejection.
            r_sec = run_cmd([
                str(self.kura_bin), "memory", "save", "--root", str(root),
                "--scope", "global", "--kind", "fact",
                "--text", f"Leak test token {make_synthetic_pat_secret()}",
                "--json",
            ])
            self.assertNotEqual(r_sec.returncode, 0)
            self.assertEqual(json.loads(r_sec.stdout)["status"], "invalid")

            # Soft char warnings succeed; hard byte caps (>16,384 B fact / >4,096 B pointer) reject.
            r_soft = run_cmd([
                str(self.kura_bin), "memory", "save", "--root", str(root),
                "--scope", "global", "--kind", "fact",
                "--text", "x" * 2100, "--json",
            ])
            self.assertEqual(r_soft.returncode, 0, r_soft.stdout + r_soft.stderr)
            d_soft = json.loads(r_soft.stdout)
            self.assertEqual(d_soft["status"], "ok")
            self.assertTrue(any("L1 budget" in w for w in d_soft.get("warnings", [])), msg=d_soft)

            r_psoft = run_cmd([
                str(self.kura_bin), "memory", "save", "--root", str(root),
                "--scope", "global", "--kind", "wiki_pointer",
                "--wiki-target", "order-queue",
                "--text", "p" * 550, "--json",
            ])
            self.assertEqual(r_psoft.returncode, 0, r_psoft.stdout + r_psoft.stderr)
            d_psoft = json.loads(r_psoft.stdout)
            self.assertEqual(d_psoft["status"], "ok")
            self.assertTrue(any("L1 budget" in w for w in d_psoft.get("warnings", [])), msg=d_psoft)

            r_cap = run_cmd([
                str(self.kura_bin), "memory", "save", "--root", str(root),
                "--scope", "global", "--kind", "fact",
                "--text", "x" * 16385, "--json",
            ])
            self.assertNotEqual(r_cap.returncode, 0)
            self.assertEqual(json.loads(r_cap.stdout)["status"], "invalid")

            r_pcap = run_cmd([
                str(self.kura_bin), "memory", "save", "--root", str(root),
                "--scope", "global", "--kind", "wiki_pointer",
                "--wiki-target", "order-queue",
                "--text", "p" * 4097, "--json",
            ])
            self.assertNotEqual(r_pcap.returncode, 0)
            self.assertEqual(json.loads(r_pcap.stdout)["status"], "invalid")

            # CAS mismatch conflict.
            r_cas = run_cmd([
                str(self.kura_bin), "memory", "save", "--root", str(root),
                "--id", pa_saved["id"],
                "--scope", "project:github.com/acme/repo-a", "--kind", "procedure",
                "--expected-sha256", "000000000000",
                "--text", "Conflicting edit.", "--json",
            ])
            self.assertNotEqual(r_cas.returncode, 0)
            self.assertEqual(json.loads(r_cas.stdout)["status"], "conflict")

            # Promote memory into L2 wiki page + recall within budget.
            draft = Path(td) / "promoted.md"
            draft.write_text(
                make_note_md("lxc-safety-guide", "LXC Safety Guide", "Avoid memory-heavy model checkers in LXC.\n", tags=["safety", "lxc"]),
                encoding="utf-8",
            )
            r_prom = run_cmd([
                str(self.kura_bin), "memory", "promote", "--root", str(root),
                "--id", glob_saved["id"],
                "--wiki-path", "notes/lxc-safety-guide.md",
                "--file", str(draft),
                "--summary", "LXC safety rule archived in notes/lxc-safety-guide.md.",
                "--json",
            ])
            self.assertEqual(r_prom.returncode, 0, r_prom.stderr)
            prom_data = json.loads(r_prom.stdout)
            self.assertTrue(prom_data["ok"])
            self.assertEqual(prom_data["wiki_page_id"], "lxc-safety-guide")

            r_rec = run_cmd([
                str(self.kura_bin), "recall", "LXC safety guide",
                "--root", str(root), "--budget", "4096", "--json",
            ])
            self.assertEqual(r_rec.returncode, 0, r_rec.stderr)
            rec_data = json.loads(r_rec.stdout)
            self.assertLessEqual(rec_data["used_bytes"], 4096)
            self.assertGreaterEqual(len(rec_data["memories"]), 1)
            self.assertGreaterEqual(len(rec_data["wiki_hits"]), 1)

            # Forget duplicate so only promoted pointer stays active, then break target for maintain check.
            r_fg = run_cmd([str(self.kura_bin), "memory", "forget", dup_id, "--root", str(root), "--json"])
            self.assertEqual(r_fg.returncode, 0, r_fg.stderr)
            (root / "notes/lxc-safety-guide.md").unlink()
            r_mnt = run_cmd([str(self.kura_bin), "maintain", "--root", str(root), "--json"])
            cats = {a["category"] for a in json.loads(r_mnt.stdout)["action_items"]}
            self.assertIn("broken_memory_pointer", cats)

    def test_mcp_http_and_rest_memory_endpoints(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kura-e2e-mem-ipc-") as td:
            root = seed_synthetic_wiki(Path(td) / "wiki")
            with McpHttpClient(self.kura_bin, root) as client:
                client.request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}})
                client.notify("notifications/initialized")

                _, saved, s_err = client.call_tool("memory_save", {
                    "scope": "global", "kind": "fact",
                    "text": "Release checks include lint, unit tests, and isolated E2E suites.",
                    "tags": ["release", "e2e"],
                })
                self.assertFalse(s_err, saved)
                mem_id = saved["id"]

                r_res = client.request("resources/list")
                self.assertIn("kura://memories", {x["uri"] for x in r_res["result"]["resources"]})
                r_read = client.request("resources/read", {"uri": "kura://memories"})
                self.assertIn(mem_id, r_read["result"]["contents"][0]["text"])

                _, srch, sr_err = client.call_tool("memory_search", {"query": "release checks E2E"})
                self.assertFalse(sr_err, srch)
                self.assertEqual(srch["results"][0]["id"], mem_id)

                _, lst, l_err = client.call_tool("memory_list", {"scope": "global"})
                self.assertFalse(l_err, lst)
                self.assertEqual(len(lst["memories"]), 1)

                _, prom, p_err = client.call_tool("memory_promote", {
                    "memory_id": mem_id,
                    "wiki_path": "notes/release-gate.md",
                    "wiki_content": make_note_md("release-gate", "Release Gate", "Run lint, unit, and E2E checks.\n", tags=["release", "e2e"]),
                    "pointer_summary": "Release gate checklist in notes/release-gate.md.",
                })
                self.assertFalse(p_err, prom)
                self.assertEqual(prom["wiki_page_id"], "release-gate")

                _, rec, rc_err = client.call_tool("kura_recall", {"query": "release gate", "budget_bytes": 4096})
                self.assertFalse(rc_err, rec)
                self.assertGreaterEqual(len(rec["memories"]), 1)
                self.assertGreaterEqual(len(rec["wiki_hits"]), 1)

                _, fg, f_err = client.call_tool("memory_forget", {"id": mem_id})
                self.assertFalse(f_err, fg)
                self.assertTrue(fg["ok"])

            proc, base = _spawn_http_server([str(self.kura_bin), "serve", "--root", str(root), "--host", "127.0.0.1", "--port", "0"])
            try:
                st, saved_http = _http_json(f"{base}/api/memory/save", method="POST", payload={
                    "scope": "project:github.com/acme/web", "kind": "rule",
                    "text": "Keep HTTP handlers strictly under 500 lines per file.",
                    "tags": ["http", "style"],
                })
                self.assertEqual(st, 200, saved_http)
                hid = str(saved_http["id"])

                st, lst_http = _http_json(f"{base}/api/memory/list?project=github.com/acme/web")
                self.assertEqual(st, 200, lst_http)
                self.assertEqual(len(lst_http["memories"]), 1)  # type: ignore[arg-type]

                st, srch_http = _http_json(f"{base}/api/memory/search", method="POST", payload={
                    "query": "HTTP handlers 500", "project": "github.com/acme/web",
                })
                self.assertEqual(st, 200, srch_http)
                self.assertEqual(srch_http["results"][0]["id"], hid)  # type: ignore[index]

                st, rec_http = _http_json(f"{base}/api/recall", method="POST", payload={
                    "query": "release gate", "budget_bytes": 4096,
                })
                self.assertEqual(st, 200, rec_http)
                self.assertGreaterEqual(len(rec_http["wiki_hits"]), 1)  # type: ignore[arg-type]

                st, fg_http = _http_json(f"{base}/api/memory/forget", method="POST", payload={"id": hid})
                self.assertEqual(st, 200, fg_http)
                self.assertTrue(fg_http["ok"])
            finally:
                proc.send_signal(signal.SIGTERM)
                proc.wait(timeout=5.0)

    def test_memory_promote_cas_conflict_preval_and_crash_resume(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kura-e2e-prom-edge-") as td:
            root = seed_synthetic_wiki(Path(td) / "wiki")
            sv = json.loads(run_cmd([
                str(self.kura_bin), "memory", "save", "--root", str(root),
                "--scope", "global", "--kind", "fact", "--force", "--json",
                "--text", "Promote edge-case verification for prevalidation, CAS conflict, and crash resume.",
            ]).stdout)
            mid = sv["id"]
            idx_before = (root / "index.md").read_text(encoding="utf-8")

            # 1. Pre-validation aborts on secret in pointer summary BEFORE touching L2 or index.md.
            good_doc = make_note_md("preval-target", "Preval Target", "Durable L2 body.\n", tags=["e2e"])
            preval_file = Path(td) / "preval.md"
            preval_file.write_text(good_doc, encoding="utf-8")
            r_sec = run_cmd([
                str(self.kura_bin), "memory", "promote", "--root", str(root),
                "--id", mid, "--wiki-path", "notes/preval-target.md",
                "--file", str(preval_file),
                "--summary", f"Leak {make_synthetic_pat_secret()}", "--json",
            ])
            self.assertNotEqual(r_sec.returncode, 0)
            self.assertFalse((root / "notes/preval-target.md").exists())
            self.assertEqual((root / "index.md").read_text(encoding="utf-8"), idx_before)
            mem_chk = json.loads(run_cmd([str(self.kura_bin), "memory", "read", mid, "--root", str(root), "--json"]).stdout)
            self.assertEqual(mem_chk["memory"]["kind"], "fact")

            # 2. L2 CAS conflict & dry_run via MCP memory_promote leave existing L2, index.md, and L1 intact.
            existing_doc = make_note_md("existing-cas", "Existing CAS", "Original CAS body v1.\n", tags=["cas"])
            preval_file.write_text(existing_doc, encoding="utf-8")
            w_ex = run_cmd([str(self.kura_bin), "write", "notes/existing-cas.md", "--file", str(preval_file), "--root", str(root)])
            self.assertEqual(w_ex.returncode, 0, w_ex.stderr)
            idx_with_ex = (root / "index.md").read_text(encoding="utf-8")

            with McpHttpClient(self.kura_bin, root) as client:
                client.request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}})
                client.notify("notifications/initialized")

                _, cas_err, is_err = client.call_tool("memory_promote", {
                    "memory_id": mid,
                    "wiki_path": "notes/existing-cas.md",
                    "wiki_content": make_note_md("existing-cas", "Existing CAS", "Overwritten v2.\n", tags=["cas"]),
                    "wiki_expected_sha256": "0000000000000000",
                    "pointer_summary": "CAS conflict pointer.",
                })
                self.assertTrue(is_err, cas_err)
                self.assertIn("conflict", cas_err.get("err", "").lower())
                self.assertEqual((root / "notes/existing-cas.md").read_text(encoding="utf-8"), existing_doc)
                self.assertEqual((root / "index.md").read_text(encoding="utf-8"), idx_with_ex)

                _, dry_res, dry_err = client.call_tool("memory_promote", {
                    "memory_id": mid,
                    "wiki_path": "notes/dry-promote.md",
                    "wiki_content": make_note_md("dry-promote", "Dry Promote", "Dry body.\n", tags=["dry"]),
                    "pointer_summary": "Dry pointer.",
                    "dry_run": True,
                })
                self.assertFalse(dry_err, dry_res)
                self.assertTrue(dry_res["ok"] and dry_res["dry_run"])
                self.assertFalse((root / "notes/dry-promote.md").exists())

            # 3. Crash-resume after L2 write before L1 shrink/index sync + idempotent retry.
            crash_doc = make_note_md("crash-resume", "Crash Resume", "Durable L2 written before crash.\n", tags=["resume"])
            crash_file = Path(td) / "crash.md"
            crash_file.write_text(crash_doc, encoding="utf-8")
            w_crash = run_cmd([
                str(self.kura_bin), "write", "notes/crash-resume.md",
                "--file", str(crash_file), "--no-sync-index", "--root", str(root),
            ])
            self.assertEqual(w_crash.returncode, 0, w_crash.stderr)
            self.assertNotIn("notes/crash-resume.md", (root / "index.md").read_text(encoding="utf-8"))

            r_res = run_cmd([
                str(self.kura_bin), "memory", "promote", "--root", str(root),
                "--id", mid, "--wiki-path", "notes/crash-resume.md",
                "--file", str(crash_file), "--summary", "Crash resume pointer.", "--json",
            ])
            self.assertEqual(r_res.returncode, 0, r_res.stderr)
            res_data = json.loads(r_res.stdout)
            self.assertTrue(res_data["ok"])
            self.assertIn("notes/crash-resume.md", (root / "index.md").read_text(encoding="utf-8"))
            mem_after = json.loads(run_cmd([str(self.kura_bin), "memory", "read", mid, "--root", str(root), "--json"]).stdout)
            self.assertEqual(mem_after["memory"]["kind"], "wiki_pointer")
            self.assertEqual(mem_after["memory"]["wiki_target"], "crash-resume")

            with McpHttpClient(self.kura_bin, root) as client:
                client.request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}})
                client.notify("notifications/initialized")

                _, idem, idem_err = client.call_tool("memory_promote", {
                    "memory_id": mid,
                    "wiki_path": "notes/crash-resume.md",
                    "wiki_content": crash_doc,
                    "pointer_summary": "Crash resume pointer.",
                })
                self.assertFalse(idem_err, idem)
                self.assertTrue(idem["ok"])
                self.assertEqual(idem["wiki_sha256"], res_data["wiki_sha256"])
                self.assertEqual(idem["memory_sha256"], res_data["memory_sha256"])

                _, mismatch, mm_err = client.call_tool("memory_promote", {
                    "memory_id": mid,
                    "wiki_path": "notes/crash-resume.md",
                    "wiki_content": crash_doc + "\nExtra drifted line.\n",
                })
                self.assertTrue(mm_err, mismatch)
                self.assertIn("already a wiki_pointer", mismatch.get("err", ""))
