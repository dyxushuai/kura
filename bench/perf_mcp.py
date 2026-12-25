"""Stdio MCP cached session benchmark helper for kura Tier 3 perf."""

from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path
from typing import Any

import perf_corpus as pc


def _rpc_call(proc: subprocess.Popen[str], req_id: int, method: str, params: dict[str, Any]) -> dict[str, Any]:
    assert proc.stdin is not None and proc.stdout is not None
    msg = json.dumps({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params})
    proc.stdin.write(msg + "\n")
    proc.stdin.flush()
    line = proc.stdout.readline()
    if not line:
        stderr = proc.stderr.read() if proc.stderr else ""
        raise RuntimeError(f"unexpected EOF from kura mcp (stderr={stderr!r})")
    return json.loads(line)


def _rpc_notify(proc: subprocess.Popen[str], method: str, params: dict[str, Any] | None = None) -> None:
    assert proc.stdin is not None
    msg: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
    if params is not None:
        msg["params"] = params
    proc.stdin.write(json.dumps(msg) + "\n")
    proc.stdin.flush()


def _parse_tool_payload(resp: dict[str, Any]) -> dict[str, Any] | None:
    res = resp.get("result")
    if not isinstance(res, dict) or res.get("isError") is not False:
        return None
    content = res.get("content")
    if not isinstance(content, list) or not content:
        return None
    return json.loads(content[0]["text"])


def measure_stdio_mcp(bin_path: str, root: Path, meta: dict[str, Any], scale: int) -> dict[str, Any]:
    env = os.environ.copy()
    env.setdefault("KURA_NO_TELEMETRY", "1")
    proc = subprocess.Popen(
        [bin_path, "mcp", "--root", str(root)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        bufsize=1,
        env=env,
    )
    idle_rss_kb, idle_hwm_kb = pc.read_proc_mem_kb(proc.pid)
    n_iter = 30 if scale <= 1000 else 15
    pqs, mqs = meta["page_queries"], meta["mem_queries"]
    tools: dict[str, list[float]] = {"wiki_search": [], "memory_search": [], "kura_recall": []}
    errs: dict[str, int] = {k: 0 for k in tools}
    rid = 1

    try:
        init_r = _rpc_call(proc, rid, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {}})
        rid += 1
        if "result" not in init_r:
            raise RuntimeError(f"stdio mcp initialize failed: {init_r}")
        _rpc_notify(proc, "notifications/initialized")

        # 6 warmup calls across wiki_search, memory_search, and kura_recall.
        for wi in range(2):
            pq, mq = pqs[wi % len(pqs)], mqs[wi % len(mqs)]
            warm_calls = [
                ("wiki_search", {"query": pq["query"], "top": 5, "min_score": 0.0}),
                ("memory_search", {"query": mq["query"], "all_scopes": True, "top": 8, "min_score": 0.0}),
                ("kura_recall", {"query": f"{pq['query']} {mq['query']}", "budget_bytes": 4096}),
            ]
            for name, args in warm_calls:
                r = _rpc_call(proc, rid, "tools/call", {"name": name, "arguments": args})
                rid += 1
                if _parse_tool_payload(r) is None:
                    raise RuntimeError(f"stdio mcp warmup {name} failed: {r}")

        for idx in range(n_iter):
            pq, mq = pqs[idx % len(pqs)], mqs[idx % len(mqs)]
            calls = [
                ("wiki_search", {"query": pq["query"], "top": 5, "min_score": 0.0}),
                ("memory_search", {"query": mq["query"], "all_scopes": True, "top": 8, "min_score": 0.0}),
                ("kura_recall", {"query": f"{pq['query']} {mq['query']}", "budget_bytes": 4096}),
            ]
            for name, args in calls:
                t0 = time.perf_counter()
                resp = _rpc_call(proc, rid, "tools/call", {"name": name, "arguments": args})
                dt_ms = (time.perf_counter() - t0) * 1000.0
                rid += 1
                pay = _parse_tool_payload(resp)
                if pay is None:
                    errs[name] += 1
                    continue
                if name in ("wiki_search", "memory_search"):
                    idx_info = pay.get("index", {})
                    valid = (
                        idx_info.get("mode") == "disk"
                        and idx_info.get("indexed") == 0
                        and len(pay.get("results", [])) > 0
                    )
                else:
                    valid = "used_bytes" in pay
                if valid:
                    tools[name].append(dt_ms)
                else:
                    errs[name] += 1

        post_rss_kb, post_hwm_kb = pc.read_proc_mem_kb(proc.pid)
    finally:
        if proc.stdin:
            proc.stdin.close()
        try:
            rc = proc.wait(timeout=10.0)
        except subprocess.TimeoutExpired:
            proc.terminate()
            rc = proc.wait(timeout=5.0)

    return {
        "exit_code": rc,
        "rss": {
            "idle_rss_mb": round(idle_rss_kb / 1024.0, 3),
            "post_burst_rss_mb": round(post_rss_kb / 1024.0, 3),
            "peak_hwm_mb": round(max(idle_hwm_kb, post_hwm_kb) / 1024.0, 3),
        },
        "aggregate": pc.summarize([v for vals in tools.values() for v in vals], sum(errs.values())),
        "tools": {k: pc.summarize(vals, errs[k]) for k, vals in tools.items()},
    }
