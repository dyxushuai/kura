"""Streamable HTTP MCP session benchmark helper for kura Tier 3 perf."""

from __future__ import annotations

import http.client
import json
import os
import re
import signal
import subprocess
import time
from pathlib import Path
from typing import Any

import perf_corpus as pc


def _http_mcp_post(
    conn: http.client.HTTPConnection,
    body_obj: dict[str, Any],
    session_id: str | None = None,
) -> tuple[int, dict[str, str], dict[str, Any]]:
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    if session_id:
        headers["Mcp-Session-Id"] = session_id
    conn.request("POST", "/mcp", body=json.dumps(body_obj).encode("utf-8"), headers=headers)
    resp = conn.getresponse()
    hdrs = {k.lower(): v for k, v in resp.getheaders()}
    raw = resp.read().decode("utf-8")
    return resp.status, hdrs, json.loads(raw) if raw else {}


def _rpc_call(
    conn: http.client.HTTPConnection,
    req_id: int,
    method: str,
    params: dict[str, Any],
    session_id: str | None = None,
) -> tuple[dict[str, str], dict[str, Any]]:
    st, hdrs, data = _http_mcp_post(conn, {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params}, session_id)
    if st != 200:
        raise RuntimeError(f"http mcp {method} failed with status {st}: {data!r}")
    return hdrs, data


def _rpc_notify(
    conn: http.client.HTTPConnection,
    method: str,
    params: dict[str, Any] | None = None,
    session_id: str | None = None,
) -> None:
    msg: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
    if params is not None:
        msg["params"] = params
    st, _, data = _http_mcp_post(conn, msg, session_id)
    if st != 202:
        raise RuntimeError(f"http mcp notify {method} failed with status {st}: {data!r}")


def _parse_tool_payload(resp: dict[str, Any]) -> dict[str, Any] | None:
    res = resp.get("result")
    if not isinstance(res, dict) or bool(res.get("isError", False)):
        return None
    content = res.get("content")
    if not isinstance(content, list) or not content:
        return None
    return json.loads(content[0]["text"])


def measure_http_mcp(bin_path: str, root: Path, meta: dict[str, Any], scale: int) -> dict[str, Any]:
    env = os.environ.copy()
    env.setdefault("KURA_NO_TELEMETRY", "1")
    proc = subprocess.Popen(
        [bin_path, "serve", "--root", str(root), "--host", "127.0.0.1", "--port", "0"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        env=env,
    )
    assert proc.stderr is not None
    bound_line = proc.stderr.readline()
    m = re.search(r"http://([^:\s]+):(\d+)/mcp", bound_line)
    if not m:
        rest = proc.stderr.read()
        proc.kill()
        proc.wait(timeout=5)
        raise RuntimeError(f"failed to start kura serve for http mcp: {bound_line!r} {rest!r}")

    host, port = m.group(1), int(m.group(2))
    idle_rss_kb, idle_hwm_kb = pc.read_proc_mem_kb(proc.pid)
    conn = http.client.HTTPConnection(host, port, timeout=60.0)
    n_iter = 30 if scale <= 1000 else 15
    pqs, mqs = meta["page_queries"], meta["mem_queries"]
    tools: dict[str, list[float]] = {"wiki_search": [], "memory_search": [], "kura_recall": []}
    errs: dict[str, int] = {k: 0 for k in tools}
    rid = 1

    try:
        init_hdrs, init_r = _rpc_call(
            conn,
            rid,
            "initialize",
            {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "perf", "version": "1"}},
        )
        rid += 1
        sid = init_hdrs.get("mcp-session-id", "")
        if "result" not in init_r or not sid:
            raise RuntimeError(f"http mcp initialize failed: {init_r} hdrs={init_hdrs}")
        _rpc_notify(conn, "notifications/initialized", session_id=sid)

        # 6 warmup calls across wiki_search, memory_search, and kura_recall.
        for wi in range(2):
            pq, mq = pqs[wi % len(pqs)], mqs[wi % len(mqs)]
            warm_calls = [
                ("wiki_search", {"query": pq["query"], "top": 5, "min_score": 0.0}),
                ("memory_search", {"query": mq["query"], "all_scopes": True, "top": 8, "min_score": 0.0}),
                ("kura_recall", {"query": f"{pq['query']} {mq['query']}", "budget_bytes": 4096}),
            ]
            for name, args in warm_calls:
                _, r = _rpc_call(conn, rid, "tools/call", {"name": name, "arguments": args}, session_id=sid)
                rid += 1
                if _parse_tool_payload(r) is None:
                    raise RuntimeError(f"http mcp warmup {name} failed: {r}")

        for idx in range(n_iter):
            pq, mq = pqs[idx % len(pqs)], mqs[idx % len(mqs)]
            calls = [
                ("wiki_search", {"query": pq["query"], "top": 5, "min_score": 0.0}),
                ("memory_search", {"query": mq["query"], "all_scopes": True, "top": 8, "min_score": 0.0}),
                ("kura_recall", {"query": f"{pq['query']} {mq['query']}", "budget_bytes": 4096}),
            ]
            for name, args in calls:
                t0 = time.perf_counter()
                try:
                    _, resp = _rpc_call(conn, rid, "tools/call", {"name": name, "arguments": args}, session_id=sid)
                except RuntimeError:
                    rid += 1
                    errs[name] += 1
                    continue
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
        conn.close()
        proc.send_signal(signal.SIGTERM)
        rc = proc.wait(timeout=10.0)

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
