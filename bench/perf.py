"""Tier 3 performance, memory RSS, and 8-process CAS concurrency benchmark for kura."""

from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import multiprocessing as mp
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import perf_corpus as pc  # noqa: E402
from perf_mcp import measure_http_mcp  # noqa: E402

os.environ.setdefault("KURA_NO_TELEMETRY", "1")
GATES_1K = {"warm_persistent_p50_ms": 15.0, "warm_persistent_p95_ms": 35.0, "incremental_sync_p50_ms": 50.0, "cold_rebuild_p50_ms": 1500.0, "peak_rss_mb": 32.0}


def _no_tel_env() -> dict[str, str]:
    return {**os.environ, "KURA_NO_TELEMETRY": os.environ.get("KURA_NO_TELEMETRY", "1")}


def measure_cold_rebuilds(bin_path: str, root: Path, timeout_s: float, runs: int = 3) -> dict[str, Any]:
    sync_times, sync_errs, sync_peak_kb = [], 0, 0
    for _ in range(runs):
        pc.clear_sqlite_cache(root)
        res = pc.run_monitored([bin_path, "sync-index", "--rebuild", "--optimize", "--root", str(root), "--json"], timeout_s)
        sync_peak_kb = max(sync_peak_kb, res["vm_hwm_kb"] or res["ru_maxrss_kb"])
        if res["timed_out"] or res["rc"] != 0:
            sync_errs += 1
        else:
            sync_times.append(res["elapsed_ms"])

    maint_times, maint_errs, maint_timed_out = [], 0, False
    maint_vmhwm_kb, maint_rumax_kb = 0, 0
    for _ in range(runs):
        pc.clear_sqlite_cache(root)
        res = pc.run_monitored([bin_path, "maintain", "--rebuild", "--optimize", "--root", str(root), "--json"], timeout_s)
        maint_vmhwm_kb = max(maint_vmhwm_kb, res["vm_hwm_kb"])
        maint_rumax_kb = max(maint_rumax_kb, res["ru_maxrss_kb"])
        if res["timed_out"]:
            maint_timed_out = True
            maint_errs += 1
            break
        if res["rc"] != 0:
            maint_errs += 1
        else:
            maint_times.append(res["elapsed_ms"])

    peak_kb = maint_vmhwm_kb if maint_vmhwm_kb > 0 else maint_rumax_kb
    return {
        "maintain_rebuild": {
            **pc.summarize(maint_times, maint_errs), "timed_out": maint_timed_out,
            "vm_hwm_mb": round(maint_vmhwm_kb / 1024.0, 3), "ru_maxrss_mb": round(maint_rumax_kb / 1024.0, 3),
            "peak_rss_mb": round(peak_kb / 1024.0, 3),
        },
        "sync_index_rebuild": {**pc.summarize(sync_times, sync_errs), "peak_rss_mb": round(sync_peak_kb / 1024.0, 3)},
    }


def measure_incremental_sync(bin_path: str, root: Path, meta: dict[str, Any], timeout_s: float, runs: int = 5) -> dict[str, Any]:
    pc.run_monitored([bin_path, "sync-index", "--root", str(root), "--json"], timeout_s)
    pc.run_monitored([bin_path, "memory", "search", "memref00000", "--root", str(root), "--all-scopes", "--min-score", "0.0", "--json"], timeout_s)
    note_rel, note_id = meta["first_note_rel"], meta["first_note_id"]
    note_path = root / note_rel
    link_id = meta["page_queries"][0]["id"] if note_id != meta["page_queries"][0]["id"] else "ent-00000"
    link_rel = "../markets/entities/ent-00000.md" if "markets/" not in note_rel else "ent-00000.md"

    mem_id = meta["mem_queries"][0]["id"]
    mem_file = next((root / "memories").rglob(f"{mem_id}.md"))
    head, _, _ = mem_file.read_text(encoding="utf-8").partition("\n---\n\n")
    l2_times, l1_times, l2_errs, l1_errs = [], [], 0, 0

    for i in range(runs):
        tok = f"incsync{i:03d}_{'z' * (i + 1)}"
        note_path.write_text(pc.make_incremental_note(note_id, "Incremental Note", link_rel, link_id, tok), encoding="utf-8")
        r2 = pc.run_monitored([bin_path, "sync-index", "--root", str(root), "--json"], timeout_s)
        if r2["rc"] != 0 or r2["timed_out"] or json.loads(r2["stdout"])["fts5"]["indexed"] < 1:
            l2_errs += 1
        else:
            l2_times.append(r2["elapsed_ms"])

        mtok = f"incmem{i:03d}_{'q' * (i + 1)}"
        mem_file.write_text(f"{head}\n---\n\nIncremental memory payload {mtok}.\n", encoding="utf-8")
        r1 = pc.run_monitored([bin_path, "memory", "search", mtok, "--root", str(root), "--all-scopes", "--min-score", "0.0", "--json"], timeout_s)
        if r1["rc"] != 0 or r1["timed_out"]:
            l1_errs += 1
        else:
            pl = json.loads(r1["stdout"])
            if pl["index"]["indexed"] < 1 or len(pl["results"]) < 1:
                l1_errs += 1
            else:
                l1_times.append(r1["elapsed_ms"])

    return {"l2_sync_index": pc.summarize(l2_times, l2_errs), "l1_memory_sync_search": pc.summarize(l1_times, l1_errs)}


def _http_call(conn: http.client.HTTPConnection, method: str, path: str, body_obj: dict[str, Any] | None = None) -> tuple[int, dict[str, str], dict[str, Any]]:
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"} if body_obj is not None else {}
    body = json.dumps(body_obj).encode("utf-8") if body_obj is not None else None
    conn.request(method, path, body=body, headers=headers)
    resp = conn.getresponse()
    raw = resp.read().decode("utf-8")
    return resp.status, {k.lower(): v for k, v in resp.getheaders()}, json.loads(raw)


def measure_persistent_serve(bin_path: str, root: Path, meta: dict[str, Any], scale: int) -> dict[str, Any]:
    proc = subprocess.Popen([bin_path, "serve", "--root", str(root), "--host", "127.0.0.1", "--port", "0"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", env=_no_tel_env())
    assert proc.stderr is not None
    bound_line = proc.stderr.readline()
    m = re.search(r"http://([^:\s]+):(\d+)/mcp", bound_line)
    if not m:
        rest = proc.stderr.read()
        proc.kill()
        proc.wait(timeout=5)
        raise RuntimeError(f"failed to start kura serve: {bound_line!r} {rest!r}")

    host, port = m.group(1), int(m.group(2))
    idle_rss_kb, idle_hwm_kb = pc.read_proc_mem_kb(proc.pid)
    conn = http.client.HTTPConnection(host, port, timeout=60.0)
    n_iter = 30 if scale <= 1000 else 15
    pqs, mqs = meta["page_queries"], meta["mem_queries"]
    keepalive_socks: set[int] = set()
    conn_close_seen = False
    eps: dict[str, list[float]] = {"get_api_search": [], "post_api_memory_search": [], "post_api_recall": [], "post_mcp_tools_call": []}
    ep_errs: dict[str, int] = {k: 0 for k in eps}

    try:
        for wi in range(6):
            q = pqs[wi % len(pqs)]["query"]
            st, hdrs, _ = _http_call(conn, "GET", f"/api/search?q={q.replace(' ', '+')}&top=5&min_score=0.0")
            if st != 200:
                raise RuntimeError(f"warmup /api/search failed with status {st}")
            conn_close_seen |= ("close" in hdrs.get("connection", "").lower())
            if conn.sock is not None:
                keepalive_socks.add(conn.sock.fileno())

        for idx in range(n_iter):
            pq, mq = pqs[idx % len(pqs)], mqs[idx % len(mqs)]
            calls = [
                ("get_api_search", "GET", f"/api/search?q={pq['query'].replace(' ', '+')}&top=5&min_score=0.0", None, lambda d: len(d.get("results", [])) > 0),
                ("post_api_memory_search", "POST", "/api/memory/search", {"query": mq["query"], "all_scopes": True, "top": 8, "min_score": 0.0}, lambda d: len(d.get("results", [])) > 0),
                ("post_api_recall", "POST", "/api/recall", {"query": f"{pq['query']} {mq['query']}", "budget_bytes": 4096}, lambda d: "used_bytes" in d),
                ("post_mcp_tools_call", "POST", "/mcp", {"jsonrpc": "2.0", "id": idx + 100, "method": "tools/call", "params": {"name": "wiki_search", "arguments": {"query": pq["query"], "top": 5, "min_score": 0.0}, "_meta": {"io.modelcontextprotocol/protocolVersion": "2026-07-28", "io.modelcontextprotocol/clientInfo": {"name": "perf", "version": "1"}, "io.modelcontextprotocol/clientCapabilities": {}}}}, lambda d: "result" in d and not d["result"].get("isError", False)),
            ]
            for key, meth, path, payload, valid_fn in calls:
                t0 = time.perf_counter()
                st, hdrs, data = _http_call(conn, meth, path, payload)
                dt_ms = (time.perf_counter() - t0) * 1000.0
                conn_close_seen |= ("close" in hdrs.get("connection", "").lower())
                if conn.sock is not None:
                    keepalive_socks.add(conn.sock.fileno())
                if st != 200 or not valid_fn(data):
                    ep_errs[key] += 1
                else:
                    eps[key].append(dt_ms)
        post_rss_kb, post_hwm_kb = pc.read_proc_mem_kb(proc.pid)
    finally:
        conn.close()
        proc.send_signal(signal.SIGTERM)
        rc = proc.wait(timeout=10)

    return {
        "exit_code": rc,
        "keep_alive": {"single_socket_reused": len(keepalive_socks) == 1, "connection_close_header": conn_close_seen, "distinct_socket_fds": len(keepalive_socks)},
        "rss": {"idle_rss_mb": round(idle_rss_kb / 1024.0, 3), "post_burst_rss_mb": round(post_rss_kb / 1024.0, 3), "peak_hwm_mb": round(max(idle_hwm_kb, post_hwm_kb) / 1024.0, 3)},
        "aggregate": pc.summarize([v for vals in eps.values() for v in vals], sum(ep_errs.values())),
        "endpoints": {k: pc.summarize(vals, ep_errs[k]) for k, vals in eps.items()},
    }


def measure_cli_cold(bin_path: str, root: Path, meta: dict[str, Any], scale: int, timeout_s: float) -> dict[str, Any]:
    n_iter = 10 if scale <= 1000 else 5
    pqs, mqs = meta["page_queries"], meta["mem_queries"]
    cmds: dict[str, list[float]] = {"cli_search": [], "cli_memory_search": [], "cli_recall": []}
    errs: dict[str, int] = {k: 0 for k in cmds}
    for i in range(n_iter):
        pq, mq = pqs[i % len(pqs)], mqs[i % len(mqs)]
        jobs = [
            ("cli_search", [bin_path, "search", pq["query"], "--root", str(root), "--min-score", "0.0", "--json"], True),
            ("cli_memory_search", [bin_path, "memory", "search", mq["query"], "--root", str(root), "--all-scopes", "--min-score", "0.0", "--json"], True),
            ("cli_recall", [bin_path, "recall", pq["query"], "--root", str(root), "--budget", "4096", "--json"], False),
        ]
        for key, argv, need_hits in jobs:
            r = pc.run_monitored(argv, timeout_s)
            ok = r["rc"] == 0 and not r["timed_out"]
            if ok and need_hits:
                ok = len(json.loads(r["stdout"]).get("results", [])) > 0
            if ok:
                cmds[key].append(r["elapsed_ms"])
            else:
                errs[key] += 1
    return {"aggregate": pc.summarize([v for vals in cmds.values() for v in vals], sum(errs.values())), "commands": {k: pc.summarize(vals, errs[k]) for k, vals in cmds.items()}}


def _worker_cmd(barrier: Any, argv: list[str], wid: int, out_q: Any) -> None:
    barrier.wait()
    t0 = time.perf_counter()
    p = subprocess.run(argv, capture_output=True, text=True, check=False, env=_no_tel_env())
    out_q.put((wid, p.returncode, (time.perf_counter() - t0) * 1000.0, p.stdout, p.stderr))


def _worker_mem_storm(barrier: Any, bin_path: str, root_str: str, wid: int, out_q: Any) -> None:
    barrier.wait()
    ok, bad, times = 0, 0, []
    env = _no_tel_env()
    for seq in range(10):
        txt = f"stormbatch w{wid}s{seq} tok{wid}_{seq} alpha{wid}{seq} beta{wid}{seq} gamma{wid}{seq}"
        t0 = time.perf_counter()
        p = subprocess.run([bin_path, "memory", "save", "--root", root_str, "--scope", "global", "--kind", "fact", "--text", txt, "--json"], capture_output=True, text=True, check=False, env=env)
        times.append((time.perf_counter() - t0) * 1000.0)
        if p.returncode == 0 and json.loads(p.stdout).get("status") == "ok":
            ok += 1
        else:
            bad += 1
    out_q.put((wid, ok, bad, times))


def _run_barrier_8(ctx: Any, target: Any, args_list: list[tuple[Any, ...]], timeout_s: float = 45.0) -> list[Any]:
    q = ctx.Queue()
    procs = [ctx.Process(target=target, args=(*a, q)) for a in args_list]
    for p in procs:
        p.start()
    for p in procs:
        p.join(timeout=timeout_s)
    return [q.get(timeout=5) for _ in range(len(procs))]


def run_cas_contention(bin_path: str) -> dict[str, Any]:
    ctx = mp.get_context("spawn")
    with tempfile.TemporaryDirectory(prefix="kura-cas-bench-") as td:
        base = Path(td)
        wiki_a = base / "wiki_a"
        cas_info = pc.seed_cas_wiki(wiki_a)
        today = pc.utc_today_iso()
        drafts, draft_shas = [], {}
        for w in range(8):
            dp = base / f"draft_{w}.md"
            content = "\n".join(["---", "id: cas-alpha", "title: CAS Alpha", "kind: note", "domain: notes", "status: active", "confidence: high", f"updated: {today}", "tags: [cas, bench]", "---", "", f"Winner worker {w} updated [cas-beta](cas-beta.md).", ""])
            dp.write_text(content, encoding="utf-8")
            drafts.append(dp)
            draft_shas[w] = hashlib.sha256(content.encode("utf-8")).hexdigest()

        b1 = ctx.Barrier(8)
        res1 = _run_barrier_8(ctx, _worker_cmd, [(b1, [bin_path, "write", "notes/cas-alpha.md", "--file", str(drafts[w]), "--expected-sha256", cas_info["target_sha"], "--root", str(wiki_a)], w) for w in range(8)])
        win1 = [r for r in res1 if r[1] == 0]
        conf1 = [r for r in res1 if r[1] == 3]
        other1 = [r for r in res1 if r[1] not in (0, 3)]
        disk_sha1 = hashlib.sha256((wiki_a / "notes/cas-alpha.md").read_bytes()).hexdigest()
        val_a1 = subprocess.run([bin_path, "validate", "--root", str(wiki_a), "--strict-graph", "--json"], capture_output=True, text=True, check=False)
        wiki_race_ok = len(win1) == 1 and len(conf1) == 7 and len(other1) == 0 and disk_sha1 == draft_shas[win1[0][0]] and val_a1.returncode == 0

        m_info = json.loads(subprocess.run([bin_path, "memory", "save", "--root", str(wiki_a), "--scope", "global", "--kind", "fact", "--text", "Initial memory CAS seed alpha beta gamma.", "--json"], capture_output=True, text=True, check=True).stdout)
        b2 = ctx.Barrier(8)
        res2 = _run_barrier_8(ctx, _worker_cmd, [(b2, [bin_path, "memory", "save", "--root", str(wiki_a), "--id", m_info["id"], "--scope", "global", "--kind", "fact", "--expected-sha256", m_info["new_sha256"], "--text", f"Concurrent memory race winner payload worker{w} uniq{w:02d}.", "--json"], w) for w in range(8)])
        m_win = [r for r in res2 if r[1] == 0 and json.loads(r[3]).get("status") == "ok"]
        m_conf = [r for r in res2 if r[1] != 0 and json.loads(r[3]).get("status") == "conflict"]
        m_read = json.loads(subprocess.run([bin_path, "memory", "read", m_info["id"], "--root", str(wiki_a), "--json"], capture_output=True, text=True, check=True).stdout)
        mem_race_ok = len(m_win) == 1 and len(m_conf) == 7 and m_read["ok"] and m_read["sha256"] == json.loads(m_win[0][3])["new_sha256"]

        wiki_b = base / "wiki_b"
        pc.seed_cas_wiki(wiki_b)
        b3 = ctx.Barrier(8)
        res3 = _run_barrier_8(ctx, _worker_mem_storm, [(b3, bin_path, str(wiki_b), w) for w in range(8)], timeout_s=60.0)
        storm_ok_cnt, storm_bad_cnt = sum(r[1] for r in res3), sum(r[2] for r in res3)
        mlist = json.loads(subprocess.run([bin_path, "memory", "list", "--root", str(wiki_b), "--json"], capture_output=True, text=True, check=True).stdout)
        msrch = json.loads(subprocess.run([bin_path, "memory", "search", "stormbatch", "--root", str(wiki_b), "--top", "100", "--min-score", "0.0", "--json"], capture_output=True, text=True, check=True).stdout)

        in_files, in_shas = [], set()
        for w in range(8):
            ip = base / f"inbox_{w}.md"
            txt = f"# Concurrent Inbox {w}\n\nPayload from worker {w} token inboxtok{w:02d}.\n"
            ip.write_text(txt, encoding="utf-8")
            in_files.append(ip)
            in_shas.add(hashlib.sha256(txt.encode("utf-8")).hexdigest())
        b4 = ctx.Barrier(8)
        res4 = _run_barrier_8(ctx, _worker_cmd, [(b4, [bin_path, "inbox", "storm-drop", "--file", str(in_files[w]), "--agent", f"worker{w}", "--root", str(wiki_b)], w) for w in range(8)])
        inbox_files = list((wiki_b / "inbox").glob("*.md"))
        disk_in_shas = {hashlib.sha256(p.read_bytes()).hexdigest() for p in inbox_files}
        val_b = subprocess.run([bin_path, "validate", "--root", str(wiki_b), "--strict-graph", "--json"], capture_output=True, text=True, check=False)
        storm_ok = (
            storm_ok_cnt == 80 and storm_bad_cnt == 0 and len(mlist.get("memories", [])) == 80 and len(msrch.get("results", [])) == 80
            and all(r[1] == 0 for r in res4) and len(inbox_files) == 8 and disk_in_shas == in_shas
            and val_b.returncode == 0 and json.loads(val_b.stdout).get("ok") is True
        )

    return {
        "test_a_wiki_write_race": {"passed": wiki_race_ok, "winners": len(win1), "conflicts": len(conf1), "other_errors": len(other1), "latency": pc.summarize([r[2] for r in res1])},
        "test_a_memory_cas_race": {"passed": mem_race_ok, "winners": len(m_win), "conflicts": len(m_conf), "latency": pc.summarize([r[2] for r in res2])},
        "test_b_multi_writer_storm": {
            "passed": storm_ok, "memory_saves_ok": storm_ok_cnt, "memory_list_count": len(mlist.get("memories", [])),
            "memory_search_found": len(msrch.get("results", [])), "inbox_files_created": len(inbox_files),
            "validate_strict_graph_ok": val_b.returncode == 0,
            "save_latency": pc.summarize([t for r in res3 for t in r[3]], storm_bad_cnt),
            "inbox_latency": pc.summarize([r[2] for r in res4]),
        },
    }


def identify_bottlenecks(results_by_scale: dict[str, Any]) -> list[dict[str, Any]]:
    s1k = results_by_scale.get("1000") or next(iter(results_by_scale.values()), None)
    if not s1k:
        return []
    s10k = results_by_scale.get("10000")
    pers = s1k["persistent_serve"]["aggregate"]
    eps = s1k["persistent_serve"]["endpoints"]
    cli = s1k["cli_cold"]["aggregate"]
    inc_l2 = s1k["incremental_sync"]["l2_sync_index"]
    inc_l1 = s1k["incremental_sync"]["l1_memory_sync_search"]
    reb_m = s1k["cold_rebuild"]["maintain_rebuild"]
    reb_s = s1k["cold_rebuild"]["sync_index_rebuild"]
    findings: list[dict[str, Any]] = []

    def _status(ratio: float) -> str:
        return "over_gate" if ratio > 1.0 else ("near_gate" if ratio >= 0.8 else "within_gate")

    def _scale_ratio(cur: dict[str, Any], nxt: dict[str, Any] | None, key: str = "p50_ms") -> float | None:
        if not nxt:
            return None
        v0, v1 = cur.get(key, 0.0), nxt.get(key, 0.0)
        return round(v1 / v0, 2) if v0 and v1 else None

    # 1. Persistent serve latency & scaling
    p50_s, p95_s = pers.get("p50_ms", 0.0), pers.get("p95_ms", 0.0)
    if pers.get("n", 0) > 0:
        slow_ep, slow_ep_val = max(eps.items(), key=lambda kv: kv[1].get("p50_ms", 0.0))
        sr_10k = _scale_ratio(pers, s10k["persistent_serve"]["aggregate"] if s10k else None)
        ep_loc = {
            "get_api_search": "app/http_cache.blood, core/mem_index_l2.blood, core/mem_index_l2_query.blood, core/rank_scoring.blood",
            "post_api_memory_search": "core/memory_index.blood, core/mem_index_l1.blood",
            "post_api_recall": "core/memory_bridge.blood, app/http_cache.blood, core/memory_index.blood",
            "post_mcp_tools_call": "app/http_server.blood, core/mcp.blood, core/mem_index_l2_query.blood",
        }.get(slow_ep, "app/http_cache.blood, core/mem_index_l2.blood, core/mem_index_l2_query.blood")
        gate_r = max(p50_s / GATES_1K["warm_persistent_p50_ms"], p95_s / GATES_1K["warm_persistent_p95_ms"])
        findings.append({
            "stage": "persistent_serve_query",
            "status": _status(gate_r),
            "impact_score": round(gate_r * (1.5 if (sr_10k or 0.0) > 12.0 else 1.0), 3),
            "location": f"app/http_server.blood, {ep_loc}",
            "observed": f"p50={p50_s}ms, p95={p95_s}ms (gate <=15/35ms); slowest={slow_ep}({slow_ep_val.get('p50_ms')}ms)" + (f"; 1k->10k={sr_10k}x" if sr_10k else ""),
            "cause": f"Slowest persistent path is {slow_ep}; 1k->10k scaling={sr_10k}x." if sr_10k else f"Slowest persistent path is {slow_ep}.",
        })

    # 2. CLI cold-process startup/open overhead vs persistent serve
    cli_p50 = cli.get("p50_ms", 0.0)
    if cli.get("n", 0) > 0 and p50_s > 0.0:
        delta = round(cli_p50 - p50_s, 3)
        share = round(delta / cli_p50, 3) if cli_p50 > 0 else 0.0
        findings.append({
            "stage": "cli_cold_startup_delta",
            "status": "within_gate" if delta < 15.0 else "near_gate",
            "impact_score": round(max(0.0, delta) / 25.0 + (0.5 if share >= 0.45 else 0.0), 3),
            "location": "app/main.blood, core/mem_index_l2_query.blood, core/memory_index.blood",
            "observed": f"cli_p50={cli_p50}ms vs serve_p50={p50_s}ms (startup_delta={delta}ms, {round(share * 100, 1)}% of CLI)",
            "cause": "Subprocess launch and per-invocation SQLite open/WAL setup dominate CLI latency." if share >= 0.45 else "Query/index work dominates over subprocess startup.",
        })

    # 3. Incremental single-file sync (L2 vs L1)
    l2_p50, l1_p50 = inc_l2.get("p50_ms", 0.0), inc_l1.get("p50_ms", 0.0)
    inc_max = max(l2_p50, l1_p50)
    inc_gate_r = inc_max / GATES_1K["incremental_sync_p50_ms"]
    inc_10k = _scale_ratio(inc_l2 if l2_p50 >= l1_p50 else inc_l1, (s10k["incremental_sync"]["l2_sync_index"] if l2_p50 >= l1_p50 else s10k["incremental_sync"]["l1_memory_sync_search"]) if s10k else None)
    inc_loc = "core/index.blood, core/index_batch.blood" if l2_p50 >= l1_p50 else "core/memory_index.blood"
    findings.append({
        "stage": "incremental_sync",
        "status": _status(inc_gate_r),
        "impact_score": round(inc_gate_r * (1.3 if (inc_10k or 0.0) > 10.0 else 1.0), 3),
        "location": inc_loc,
        "observed": f"l2_p50={l2_p50}ms, l1_p50={l1_p50}ms (gate <=50ms)" + (f"; 1k->10k={inc_10k}x" if inc_10k else ""),
        "cause": f"{'L2 sync-index' if l2_p50 >= l1_p50 else 'L1 memory sync'} dominates incremental update latency.",
    })

    # 4. Cold rebuild: maintain vs sync-index split + 1k->10k scaling
    m_p50 = reb_m.get("p50_ms")
    s_p50 = reb_s.get("p50_ms", 0.0)
    m_timed_out = bool(reb_m.get("timed_out", False))
    m_gate_r = 10.0 if m_timed_out else (float(m_p50 or 0.0) / GATES_1K["cold_rebuild_p50_ms"])
    m_10k = _scale_ratio(reb_m, s10k["cold_rebuild"]["maintain_rebuild"] if s10k else None)
    s_10k = _scale_ratio(reb_s, s10k["cold_rebuild"]["sync_index_rebuild"] if s10k else None)
    if m_timed_out or (m_p50 is not None and (m_p50 - s_p50) > s_p50):
        reb_loc, reb_cause = "core/maintain.blood, core/maintain_mentions.blood, core/validate.blood, core/memory_bridge.blood", "Maintain validation/hygiene overhead exceeds SQLite doc store / CSR index rebuild."
    elif (m_10k or 0.0) > 15.0 or (s_10k or 0.0) > 15.0:
        reb_loc, reb_cause = "core/index.blood, core/index_batch.blood, core/maintain.blood", f"Super-linear 1k->10k rebuild scaling (maintain={m_10k}x, sync_index={s_10k}x)."
    else:
        reb_loc, reb_cause = "core/index.blood, core/index_batch.blood", "SQLite doc store / CSR index rebuild dominates cold rebuild time; scaling remains bounded."
    findings.append({
        "stage": "cold_rebuild",
        "status": "over_gate" if m_timed_out else _status(m_gate_r),
        "impact_score": round(m_gate_r * (1.5 if ((m_10k or 0.0) > 15.0 or (s_10k or 0.0) > 15.0) else 1.0), 3),
        "location": reb_loc,
        "observed": f"maintain_p50={m_p50 if not m_timed_out else 'timeout'}ms, sync_index_p50={s_p50}ms (gate <=1500ms)" + (f"; 1k->10k={m_10k}x/{s_10k}x" if m_10k or s_10k else ""),
        "cause": reb_cause,
    })

    # 5. Peak RSS
    peak_1k = max(reb_m.get("peak_rss_mb", 0.0), s1k["persistent_serve"]["rss"]["peak_hwm_mb"])
    rss_r = peak_1k / GATES_1K["peak_rss_mb"]
    peak_10k = max(s10k["cold_rebuild"]["maintain_rebuild"].get("peak_rss_mb", 0.0), s10k["persistent_serve"]["rss"]["peak_hwm_mb"]) if s10k else None
    findings.append({
        "stage": "peak_memory_rss",
        "status": _status(rss_r),
        "impact_score": round(rss_r, 3),
        "location": "core/index.blood, core/validate.blood, core/maintain.blood",
        "observed": f"1k_peak_rss={peak_1k}MB (gate <=32MB)" + (f", 10k_peak_rss={peak_10k}MB" if peak_10k is not None else ""),
        "cause": "Peak RSS approaches/exceeds 32MB ceiling." if rss_r >= 0.8 else "Peak RSS remains well within 32MB ceiling.",
    })

    findings.sort(key=lambda item: item["impact_score"], reverse=True)
    return findings


def evaluate_gates_1k(s1k: dict[str, Any] | None, cas: dict[str, Any]) -> dict[str, Any]:
    if not s1k:
        return {"evaluated": False}
    pers, inc, reb_m = s1k["persistent_serve"]["aggregate"], s1k["incremental_sync"], s1k["cold_rebuild"]["maintain_rebuild"]
    mcp = s1k["http_mcp"]["aggregate"]
    peak_rss = max(reb_m.get("peak_rss_mb", 0.0), s1k["persistent_serve"]["rss"]["peak_hwm_mb"])
    cas_ok = cas["test_a_wiki_write_race"]["passed"] and cas["test_a_memory_cas_race"]["passed"] and cas["test_b_multi_writer_storm"]["passed"]
    checks = {
        "warm_persistent_p50_le_15ms": pers.get("p50_ms", 9999.0) <= GATES_1K["warm_persistent_p50_ms"],
        "warm_persistent_p95_le_35ms": pers.get("p95_ms", 9999.0) <= GATES_1K["warm_persistent_p95_ms"],
        "warm_persistent_zero_errors": pers.get("errors", 1) == 0,
        "incremental_l2_sync_le_50ms": inc["l2_sync_index"].get("p50_ms", 9999.0) <= GATES_1K["incremental_sync_p50_ms"],
        "incremental_l1_sync_le_50ms": inc["l1_memory_sync_search"].get("p50_ms", 9999.0) <= GATES_1K["incremental_sync_p50_ms"],
        "incremental_sync_zero_errors": inc["l2_sync_index"].get("errors", 0) == 0 and inc["l1_memory_sync_search"].get("errors", 0) == 0,
        "cold_rebuild_maintain_le_1500ms": (not reb_m.get("timed_out", False)) and reb_m.get("errors", 0) == 0 and reb_m.get("p50_ms", 999999.0) <= GATES_1K["cold_rebuild_p50_ms"],
        "peak_rss_le_32mb": peak_rss <= GATES_1K["peak_rss_mb"],
        "cas_8proc_zero_corruption": cas_ok,
        "http_mcp_p50_le_15ms": mcp.get("p50_ms", 9999.0) <= GATES_1K["warm_persistent_p50_ms"],
        "http_mcp_p95_le_35ms": mcp.get("p95_ms", 9999.0) <= GATES_1K["warm_persistent_p95_ms"],
        "http_mcp_zero_errors": mcp.get("errors", 1) == 0,
    }
    return {"evaluated": True, "all_passed": all(checks.values()), "checks": checks}


def _default_bin_path() -> str:
    repo_bin = Path(__file__).resolve().parent.parent / "kura"
    return str(repo_bin) if os.access(repo_bin, os.X_OK) else str(Path.home() / ".local/bin/kura")


def benchmark_scale(bin_path: str, scale: int, timeout_s: float) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix=f"kura-perf-{scale}-") as td:
        root, t0 = Path(td) / "wiki", time.perf_counter()
        meta = pc.generate_corpus(root, scale, seed=42)
        return {
            "scale": scale, "corpus_gen_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "cold_rebuild": measure_cold_rebuilds(bin_path, root, timeout_s, runs=3),
            "persistent_serve": measure_persistent_serve(bin_path, root, meta, scale),
            "http_mcp": measure_http_mcp(bin_path, root, meta, scale),
            "cli_cold": measure_cli_cold(bin_path, root, meta, scale, timeout_s),
            "incremental_sync": measure_incremental_sync(bin_path, root, meta, timeout_s, runs=5),
        }


def main() -> int:
    ap = argparse.ArgumentParser(description="Tier 3 performance & concurrency benchmark for kura.")
    ap.add_argument("--bin", default=_default_bin_path(), help="Path to kura binary")
    ap.add_argument("--scales", default="100,1000,10000", help="Comma-separated corpus scales")
    ap.add_argument("--timeout", type=float, default=300.0, help="Per-command timeout in seconds")
    ap.add_argument("--json", action="store_true", help="Print JSON report to stdout")
    ap.add_argument("--out", default="", help="Optional output file path for JSON report")
    args = ap.parse_args()
    bin_path = str(Path(args.bin).expanduser().resolve())
    if not os.access(bin_path, os.X_OK):
        raise SystemExit(f"kura binary not executable: {bin_path}")
    scales = [int(s.strip()) for s in args.scales.split(",") if s.strip()]
    results_by_scale = {str(sc): benchmark_scale(bin_path, sc, args.timeout) for sc in scales}
    cas = run_cas_contention(bin_path)
    report = {
        "benchmark": "kura_tier3_perf", "bin": bin_path, "scales": scales, "results_by_scale": results_by_scale,
        "cas_contention": cas, "gates_1k": evaluate_gates_1k(results_by_scale.get("1000"), cas), "bottlenecks": identify_bottlenecks(results_by_scale),
    }
    encoded = json.dumps(report, indent=2)
    if args.out:
        Path(args.out).write_text(encoded + "\n", encoding="utf-8")
    if args.json:
        print(encoded)
    else:
        for sc_key, res in results_by_scale.items():
            p, m_mcp, c = res["persistent_serve"]["aggregate"], res["http_mcp"]["aggregate"], res["cli_cold"]["aggregate"]
            m, s = res["cold_rebuild"]["maintain_rebuild"], res["cold_rebuild"]["sync_index_rebuild"]
            print(f"[scale={sc_key}] serve p50={p.get('p50_ms')}ms p95={p.get('p95_ms')}ms | mcp p50={m_mcp.get('p50_ms')}ms p95={m_mcp.get('p95_ms')}ms | cli p50={c.get('p50_ms')}ms | sync_reb={s.get('p50_ms')}ms | maint_reb={m.get('p50_ms')}ms rss={m.get('peak_rss_mb')}MB")
        print(f"[cas_8proc] wiki_race={cas['test_a_wiki_write_race']['passed']} mem_race={cas['test_a_memory_cas_race']['passed']} storm={cas['test_b_multi_writer_storm']['passed']}")
        print(f"[gates_1k] {report['gates_1k']}")
    gates = report["gates_1k"]
    return 1 if gates.get("evaluated") and not gates.get("all_passed") else 0


if __name__ == "__main__":
    raise SystemExit(main())
