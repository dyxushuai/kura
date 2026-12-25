"""Deterministic synthetic corpus generator, stats, and monitored process helpers for kura Tier 3 perf."""

from __future__ import annotations

import datetime as dt
import hashlib
import math
import os
import random
import statistics
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

TOPIC_BANK = (
    "orderbook", "latency", "queue", "settlement", "cache", "sqlite", "router",
    "telemetry", "failover", "checkpoint", "snapshot", "consensus", "throughput",
    "backpressure", "sharding", "compaction", "indexing", "tokenizer", "ranking",
    "pipeline", "scheduler", "worker", "broker", "ledger", "auction", "clearing",
    "liquidity", "spread", "depth", "tick", "batching", "protocol", "framing",
    "socket", "keepalive", "storage", "journal", "recovery", "parity", "hygiene",
    "budget", "recall", "memory", "pointer", "schema", "manifest", "graph", "anchor",
)

SCOPES = (
    "global",
    *(f"project:github.com/acme/repo-{k}" for k in range(8)),
    *(f"agent:bot-{k}" for k in range(4)),
)
MEM_KINDS = ("fact", "rule", "preference", "procedure", "episode")


def utc_today_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).date().isoformat()


def utc_yesterday_iso() -> str:
    return (dt.datetime.now(dt.timezone.utc).date() - dt.timedelta(days=1)).isoformat()


def percentile(sorted_vals: list[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    pos = (len(sorted_vals) - 1) * q
    lo = int(math.floor(pos))
    hi = min(lo + 1, len(sorted_vals) - 1)
    frac = pos - lo
    return sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac


def summarize(samples_ms: list[float], errors: int = 0) -> dict[str, Any]:
    n = len(samples_ms)
    if n == 0:
        return {"n": 0, "errors": errors}
    s = sorted(samples_ms)
    mean = statistics.fmean(s)
    stdev = statistics.stdev(s) if n >= 2 else 0.0
    p25, p75 = percentile(s, 0.25), percentile(s, 0.75)
    half_ci = 1.96 * stdev / math.sqrt(n) if n >= 2 else 0.0
    return {
        "n": n, "errors": errors, "min_ms": round(s[0], 3),
        "p50_ms": round(percentile(s, 0.50), 3), "p95_ms": round(percentile(s, 0.95), 3),
        "p99_ms": round(percentile(s, 0.99), 3), "max_ms": round(s[-1], 3),
        "mean_ms": round(mean, 3), "stdev_ms": round(stdev, 3),
        "iqr_ms": round(p75 - p25, 3), "iqr_range_ms": [round(p25, 3), round(p75, 3)],
        "ci95_ms": [round(mean - half_ci, 3), round(mean + half_ci, 3)],
    }


def read_proc_mem_kb(pid: int) -> tuple[int, int]:
    """Return (VmRSS_kB, VmHWM_kB) from /proc/<pid>/status after execve, or (0, 0)."""
    rss_kb, hwm_kb = 0, 0
    try:
        comm = Path(f"/proc/{pid}/comm").read_text(encoding="utf-8").strip()
        if comm.startswith("python"):
            return 0, 0
        text = Path(f"/proc/{pid}/status").read_text(encoding="utf-8")
    except OSError:
        return 0, 0
    for line in text.splitlines():
        if line.startswith("VmRSS:"):
            rss_kb = int(line.split()[1])
        elif line.startswith("VmHWM:"):
            hwm_kb = int(line.split()[1])
    return rss_kb, hwm_kb


def run_monitored(argv: list[str], timeout_s: float) -> dict[str, Any]:
    """Run a subprocess, capturing wall time, stdout/stderr, VmHWM, and wait4 ru_maxrss."""
    with tempfile.TemporaryFile() as out_f, tempfile.TemporaryFile() as err_f:
        t0 = time.perf_counter()
        proc = subprocess.Popen(argv, stdout=out_f, stderr=err_f)
        peak_hwm_kb, peak_rss_kb, rc, ru_maxrss_kb, timed_out = 0, 0, -1, 0, False
        while True:
            rss_kb, hwm_kb = read_proc_mem_kb(proc.pid)
            peak_rss_kb = max(peak_rss_kb, rss_kb)
            peak_hwm_kb = max(peak_hwm_kb, hwm_kb)
            wpid, status, rusage = os.wait4(proc.pid, os.WNOHANG)
            if wpid == proc.pid:
                rc = os.waitstatus_to_exitcode(status)
                ru_maxrss_kb = int(rusage.ru_maxrss)
                proc.returncode = rc
                break
            if (time.perf_counter() - t0) > timeout_s:
                timed_out = True
                proc.kill()
                _, status, rusage = os.wait4(proc.pid, 0)
                rc = os.waitstatus_to_exitcode(status)
                ru_maxrss_kb = int(rusage.ru_maxrss)
                proc.returncode = rc
                break
            time.sleep(0.005)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        out_f.seek(0)
        err_f.seek(0)
        return {
            "rc": rc, "timed_out": timed_out, "elapsed_ms": elapsed_ms,
            "vm_hwm_kb": max(peak_hwm_kb, peak_rss_kb), "ru_maxrss_kb": ru_maxrss_kb,
            "peak_rss_mb": round(max(peak_hwm_kb, peak_rss_kb) / 1024.0, 3) if max(peak_hwm_kb, peak_rss_kb) > 0 else round(ru_maxrss_kb / 1024.0, 3),
            "stdout": out_f.read().decode("utf-8", errors="replace"),
            "stderr": err_f.read().decode("utf-8", errors="replace"),
        }


def clear_sqlite_cache(root: Path) -> None:
    cache_dir = root / ".cache"
    if cache_dir.is_dir():
        for p in cache_dir.iterdir():
            if ".sqlite" in p.name:
                p.unlink(missing_ok=True)


def scope_bucket_rel(scope: str) -> str:
    if scope == "global":
        return "memories/global"
    if scope.startswith("project:"):
        return f"memories/projects/{scope[8:].replace('/', '__').replace(':', '__').lower()}"
    if scope.startswith("agent:"):
        return f"memories/agents/{scope[6:].replace('/', '__').replace(':', '__').lower()}"
    raise ValueError(f"unsupported scope: {scope}")


def mint_mem_id(scope: str, kind: str, text: str) -> str:
    digest = hashlib.sha256(f"{scope}\n{kind}\n{text.strip()}".encode("utf-8")).hexdigest()
    return f"m_{digest[:12]}"


def _page_spec(idx: int) -> tuple[str, str, str]:
    b = idx % 6
    if b == 0:
        return f"markets/entities/ent-{idx:05d}.md", f"ent-{idx:05d}", "entity"
    if b == 1:
        return f"markets/concepts/con-{idx:05d}.md", f"con-{idx:05d}", "concept"
    if b == 2:
        return f"markets/cases/case-{idx:05d}.md", f"case-{idx:05d}", "case"
    if b == 3:
        return f"systems/sys-{idx:05d}.md", f"sys-{idx:05d}", "note"
    if b == 4:
        return f"ops/ops-{idx:05d}.md", f"ops-{idx:05d}", "note"
    return f"notes/note-{idx:05d}.md", f"note-{idx:05d}", "note"


def generate_corpus(root: Path, scale: int, seed: int = 42) -> dict[str, Any]:
    """Generate `scale` valid domain .md pages and `scale` L1 memories deterministically."""
    if scale < 2:
        raise ValueError("scale must be >= 2 for cyclic inbound graph links")
    rng = random.Random(seed)
    today, yesterday = utc_today_iso(), utc_yesterday_iso()
    for d in ("markets/entities", "markets/concepts", "markets/cases", "systems", "ops", "notes", "inbox", "sources", "memories/global"):
        (root / d).mkdir(parents=True, exist_ok=True)

    specs = [_page_spec(i) for i in range(scale)]
    idx_lines = [
        "---", "id: index", "title: Synthetic benchmark index", "kind: index",
        "domain: root", f"updated: {today}", "---", "", "# Synthetic benchmark index",
        "", "<!-- kura:generated-index -->", "",
    ]
    page_queries: list[dict[str, str]] = []
    for i, (rel, pid, kind) in enumerate(specs):
        domain = rel.split("/", 1)[0]
        next_rel, next_id, _ = specs[(i + 1) % scale]
        link_rel = os.path.relpath(next_rel, start=os.path.dirname(rel)).replace("\\", "/")
        w1, w2, w3 = rng.sample(TOPIC_BANK, 3)
        cluster, doc_tok, alias = f"cluster{i % 20:02d}", f"docref{i:05d}", f"synalias{i:05d}"
        title = f"Synthetic {kind.title()} {i:05d} {w1}"
        fm = ["---", f"id: {pid}", f"title: {title}", f"kind: {kind}", f"domain: {domain}", "status: active", "confidence: high"]
        if kind == "case":
            fm.append(f"event_date: {yesterday}")
        if kind in ("entity", "case"):
            fm.append(f"observed_at: {today}")
        fm.extend([f"updated: {today}", f"tags: [{domain}, {w1}, {cluster}]"])
        if kind in ("entity", "concept"):
            fm.append(f"aliases: [{alias}]")
        if kind == "entity":
            fm.extend(["wallets:", f"  - 0x{i + 1:040x}"])
        fm.extend(["---", "", f"Topic summary for {doc_tok} covering {w1}, {w2}, and {w3} in {cluster}.", f"Related reference: [{next_id}]({link_rel}).", ""])
        if i % 10 == 0:
            fm.extend(["## Unverified gaps", "", f"- Pending verification for {doc_tok} {w3}.", ""])
        (root / rel).write_text("\n".join(fm), encoding="utf-8")
        idx_lines.append(f"- [{title}]({rel})")
        if i < 64:
            page_queries.append({"id": pid, "query": f"{doc_tok} {w1} {w2}", "alias": alias})

    (root / "index.md").write_text("\n".join(idx_lines) + "\n", encoding="utf-8")
    (root / "log.md").write_text(f"# Wiki operation log\n\n## [{today}] ingest | synthetic perf corpus\n\n- Seeded {scale} domain pages.\n", encoding="utf-8")

    mem_queries: list[dict[str, str]] = []
    seen_ids: set[str] = set()
    for i in range(scale):
        scope, kind = SCOPES[i % len(SCOPES)], MEM_KINDS[i % len(MEM_KINDS)]
        w1, w2, w3 = rng.sample(TOPIC_BANK, 3)
        mcluster, mtok = f"mcluster{i % 20:02d}", f"memref{i:05d}"
        text = f"Memory {mtok} tracks {w1} {w2} {w3} pipeline state in {mcluster}."
        mid = mint_mem_id(scope, kind, text)
        while mid in seen_ids:
            text += f" r{i}"
            mid = mint_mem_id(scope, kind, text)
        seen_ids.add(mid)
        bdir = root / scope_bucket_rel(scope)
        bdir.mkdir(parents=True, exist_ok=True)
        md = "\n".join([
            "---", f"id: {mid}", f'scope: "{scope}"', f"kind: {kind}", "state: active", "origin: agent",
            f"observed_at: {today}", f"updated: {today}", f"tags: [bench, {w1}, {mcluster}]",
            f'why: "Synthetic note for {w1} benchmark coverage."', "---", "", text, "",
        ])
        (bdir / f"{mid}.md").write_text(md, encoding="utf-8")
        if i < 64:
            mem_queries.append({"id": mid, "scope": scope, "query": f"{mtok} {w1} {w2}"})

    return {
        "scale": scale, "seed": seed,
        "first_note_rel": specs[5][0] if scale > 5 else specs[0][0],
        "first_note_id": specs[5][1] if scale > 5 else specs[0][1],
        "page_queries": page_queries, "mem_queries": mem_queries,
    }


def make_incremental_note(page_id: str, title: str, link_target_rel: str, link_id: str, token: str) -> str:
    today = utc_today_iso()
    return "\n".join([
        "---", f"id: {page_id}", f"title: {title} {token}", "kind: note", "domain: notes",
        "status: active", "confidence: high", f"updated: {today}", "tags: [notes, bench, incremental]",
        "---", "", f"Incremental sync payload {token} for {page_id}.",
        f"Related reference: [{link_id}]({link_target_rel}).", "",
    ])


def seed_cas_wiki(root: Path) -> dict[str, str]:
    """Create a minimal strict-graph-valid wiki for CAS contention tests."""
    today = utc_today_iso()
    for d in ("markets/entities", "systems", "ops", "notes", "inbox", "sources"):
        (root / d).mkdir(parents=True, exist_ok=True)
    alpha = "\n".join([
        "---", "id: cas-alpha", "title: CAS Alpha", "kind: note", "domain: notes", "status: active",
        "confidence: high", f"updated: {today}", "tags: [cas, bench]", "---", "",
        "Initial alpha content linked to [cas-beta](cas-beta.md).", "",
    ])
    beta = "\n".join([
        "---", "id: cas-beta", "title: CAS Beta", "kind: note", "domain: notes", "status: active",
        "confidence: high", f"updated: {today}", "tags: [cas, bench]", "---", "",
        "Initial beta content linked to [cas-alpha](cas-alpha.md).", "",
    ])
    (root / "notes/cas-alpha.md").write_text(alpha, encoding="utf-8")
    (root / "notes/cas-beta.md").write_text(beta, encoding="utf-8")
    (root / "index.md").write_text("\n".join([
        "---", "id: index", "title: CAS Benchmark Wiki", "kind: index", "domain: root", f"updated: {today}", "---", "",
        "# CAS Benchmark Wiki", "", "<!-- kura:generated-index -->", "",
        "- [CAS Alpha](notes/cas-alpha.md)", "- [CAS Beta](notes/cas-beta.md)", "",
    ]), encoding="utf-8")
    (root / "log.md").write_text(f"# Wiki operation log\n\n## [{today}] ingest | cas benchmark fixture\n\n- Seeded CAS fixture.\n", encoding="utf-8")
    return {"target_rel": "notes/cas-alpha.md", "target_sha": hashlib.sha256(alpha.encode("utf-8")).hexdigest()}
