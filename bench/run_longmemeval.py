"""LongMemEval-S Tier 2 L1 memory benchmark driving real kura binary."""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import re
import sys
import tempfile
import time
from contextlib import nullcontext
from pathlib import Path
from typing import Any

from bench.common import (
    CACHE_DIR,
    KuraServer,
    chunk_text_utf8,
    ensure_downloaded,
    init_wiki_root,
    latency_stats,
    resolve_kura_bin,
    write_json_atomic,
)
from bench.embed_server import LocalEmbedServer

LONGMEMEVAL_URL = (
    "https://huggingface.co/datasets/xiaowu0162/longmemeval-cleaned/resolve/main/longmemeval_s_cleaned.json"
)


def ensure_longmemeval_dataset() -> Path:
    """Download longmemeval_s_cleaned.json into .cache/bench/longmemeval/."""
    dest = CACHE_DIR / "longmemeval" / "longmemeval_s_cleaned.json"
    return ensure_downloaded(LONGMEMEVAL_URL, dest, min_bytes=10_000_000, timeout=300.0)


def _safe_tag(raw: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", raw.lower()).strip("-")
    return (slug[:48].strip("-")) or "sess"


def _session_chunks(session: list[dict[str, Any]], max_bytes: int = 750) -> list[str]:
    """Pack conversation turns within one session into <= max_bytes UTF-8 chunks."""
    chunks: list[str] = []
    cur = ""
    for turn in session:
        role = str(turn.get("role") or "user").strip()
        content = str(turn.get("content") or "").strip()
        if not content:
            continue
        piece = f"{role}: {content}"
        piece_chunks = chunk_text_utf8(piece, max_bytes=max_bytes)
        for pc in piece_chunks:
            cand = f"{cur}\n{pc}".strip() if cur else pc
            if len(cand.encode("utf-8")) <= max_bytes:
                cur = cand
            else:
                if cur:
                    chunks.append(cur)
                cur = pc
    if cur:
        chunks.append(cur)
    return chunks


def _eval_one_instance(args: tuple[dict[str, Any], str, str | None]) -> dict[str, Any]:
    item, bin_str, embed_url = args
    bin_path = Path(bin_str)
    qid = str(item["question_id"])
    qtype = str(item.get("question_type") or "unknown")
    question = str(item["question"])
    is_abs = qid.endswith("_abs") or "_abs" in qid
    answer_sids = [str(s) for s in (item.get("answer_session_ids") or [])]
    answer_set = set(answer_sids)
    scope = f"project:dir:/bench/longmemeval/{_safe_tag(qid)}"

    t_start = time.perf_counter()
    saved_chunks = 0
    embed_sync_s = 0.0
    mem_to_sess: dict[str, str] = {}

    with tempfile.TemporaryDirectory(prefix=f"kura-lme-{_safe_tag(qid)[:16]}-") as td:
        root = Path(td) / "wiki"
        init_wiki_root(root, title=f"LME {qid}")
        # Ingest without KURA_EMBED_URL first so save_memory does not trigger batch=1 auto-embeds.
        with KuraServer(bin_path, root, timeout=120.0) as srv:
            s_ids = item.get("haystack_session_ids") or []
            s_dates = item.get("haystack_dates") or []
            sessions = item.get("haystack_sessions") or []

            for s_idx, (sess_id_raw, sess) in enumerate(zip(s_ids, sessions)):
                sess_id = str(sess_id_raw)
                tag = _safe_tag(sess_id)
                date_str = str(s_dates[s_idx]) if s_idx < len(s_dates) else ""
                chunks = _session_chunks(sess, max_bytes=750)
                for chunk in chunks:
                    payload = {
                        "scope": scope,
                        "kind": "episode",
                        "text": chunk,
                        "tags": [tag],
                        "source_session": sess_id,
                        "why": f"session_date:{date_str}" if date_str else "",
                        "force": True,
                    }
                    st, resp = srv.memory_save(payload)
                    if st == 200 and "id" in resp:
                        mem_to_sess[str(resp["id"])] = sess_id
                        saved_chunks += 1

            if not embed_url:
                t_q0 = time.perf_counter()
                res_def = srv.memory_search(question, project=f"dir:/bench/longmemeval/{_safe_tag(qid)}", top=25, min_score=0.5)
                lat_def_ms = (time.perf_counter() - t_q0) * 1000.0

                t_q1 = time.perf_counter()
                res_zero = srv.memory_search(question, project=f"dir:/bench/longmemeval/{_safe_tag(qid)}", top=25, min_score=0.0)
                lat_zero_ms = (time.perf_counter() - t_q1) * 1000.0

        if embed_url:
            with KuraServer(bin_path, root, timeout=300.0, extra_env={"KURA_EMBED_URL": embed_url}) as srv:
                t_emb = time.perf_counter()
                for attempt in range(3):
                    try:
                        srv.embed_sync(kind="mem")
                        break
                    except RuntimeError:
                        if attempt == 2:
                            raise
                        time.sleep(0.5)
                embed_sync_s = time.perf_counter() - t_emb

                t_q0 = time.perf_counter()
                res_def = srv.memory_search(question, project=f"dir:/bench/longmemeval/{_safe_tag(qid)}", top=25, min_score=0.5)
                lat_def_ms = (time.perf_counter() - t_q0) * 1000.0

                t_q1 = time.perf_counter()
                res_zero = srv.memory_search(question, project=f"dir:/bench/longmemeval/{_safe_tag(qid)}", top=25, min_score=0.0)
                lat_zero_ms = (time.perf_counter() - t_q1) * 1000.0

    elapsed_s = time.perf_counter() - t_start
    hits_def = res_def.get("results", [])
    hits_zero = res_zero.get("results", [])

    def _recall_metrics(hits: list[dict[str, Any]]) -> tuple[float, float, float]:
        if not answer_set:
            return 0.0, 0.0, 0.0
        chunk_sids = {mem_to_sess.get(str(h.get("id", "")), "") for h in hits[:5]}
        sess_top5: list[str] = []
        seen_s: set[str] = set()
        for h in hits:
            sid = mem_to_sess.get(str(h.get("id", "")), "")
            if sid and sid not in seen_s:
                seen_s.add(sid)
                sess_top5.append(sid)
                if len(sess_top5) >= 5:
                    break
        sess_matched = len(answer_set & set(sess_top5))
        chunk_matched = len(answer_set & chunk_sids)
        return (
            sess_matched / len(answer_set),
            chunk_matched / len(answer_set),
            (1.0 if sess_matched > 0 else 0.0),
        )

    r5_def, cr5_def, any_def = _recall_metrics(hits_def)
    r5_zero, cr5_zero, any_zero = _recall_metrics(hits_zero)
    return {
        "question_id": qid,
        "question_type": qtype,
        "is_abstention": is_abs,
        "saved_chunks": saved_chunks,
        "recall_at_5_default": r5_def,
        "chunk_recall_at_5_default": cr5_def,
        "any_at_5_default": any_def,
        "recall_at_5_min0": r5_zero,
        "chunk_recall_at_5_min0": cr5_zero,
        "any_at_5_min0": any_zero,
        "abstained_default": (len(hits_def) == 0),
        "hits_default_count": len(hits_def),
        "hits_min0_count": len(hits_zero),
        "lat_default_ms": lat_def_ms,
        "lat_min0_ms": lat_zero_ms,
        "embed_sync_s": embed_sync_s,
        "elapsed_s": elapsed_s,
    }


def _stratified_sample(
    data: list[dict[str, Any]],
    limit: int,
    *,
    include_all_abs: bool = False,
) -> list[dict[str, Any]]:
    """Sample proportionally across abstention and all question_type buckets."""
    if limit <= 0 or limit >= len(data):
        return data
    pos = [x for x in data if "_abs" not in str(x["question_id"])]
    ab = [x for x in data if "_abs" in str(x["question_id"])]
    if include_all_abs:
        n_abs = len(ab)
    else:
        n_abs = min(len(ab), max(1, round(limit * len(ab) / len(data)))) if ab else 0
    n_pos = min(len(pos), max(0, limit - n_abs))

    buckets: dict[str, list[dict[str, Any]]] = {}
    for x in pos:
        buckets.setdefault(str(x.get("question_type") or "unknown"), []).append(x)
    keys = sorted(buckets)
    counts = {k: int(n_pos * len(buckets[k]) / max(1, len(pos))) for k in keys}
    # Ensure every non-empty bucket gets at least 1 item when n_pos >= len(keys), then fill remainder.
    if n_pos >= len(keys):
        for k in keys:
            if counts[k] == 0:
                counts[k] = 1
    while sum(counts.values()) > n_pos:
        k = max(keys, key=lambda x: counts[x])
        counts[k] -= 1
    rem = n_pos - sum(counts.values())
    idx = 0
    while rem > 0 and keys:
        k = keys[idx % len(keys)]
        if counts[k] < len(buckets[k]):
            counts[k] += 1
            rem -= 1
        idx += 1

    sampled: list[dict[str, Any]] = []
    for k in keys:
        sampled.extend(buckets[k][: counts[k]])
    sampled.extend(ab[:n_abs])
    return sampled


def run_longmemeval(
    bin_path: Path,
    *,
    limit: int = 0,
    include_all_abs: bool = False,
    workers: int | None = None,
    hybrid: bool = False,
    embed_url: str | None = None,
) -> dict[str, Any]:
    """Run LongMemEval-S retrieval and abstention benchmark."""
    ds_path = ensure_longmemeval_dataset()
    data: list[dict[str, Any]] = json.loads(ds_path.read_text(encoding="utf-8"))
    if limit > 0:
        items = _stratified_sample(data, limit, include_all_abs=include_all_abs)
    elif include_all_abs:
        items = data
    else:
        items = data

    default_w = min(6 if (hybrid or embed_url) else 8, os.cpu_count() or 4)
    n_workers = workers if workers and workers > 0 else default_w
    t0 = time.perf_counter()
    results: list[dict[str, Any]] = []
    ctx = LocalEmbedServer() if (hybrid and not embed_url) else nullcontext(None)
    with ctx as srv_emb:
        active_url = embed_url or (srv_emb.url if srv_emb is not None else None)
        tasks = [(item, str(bin_path), active_url) for item in items]
        if n_workers == 1 or len(tasks) <= 1:
            for t in tasks:
                results.append(_eval_one_instance(t))
        else:
            with concurrent.futures.ProcessPoolExecutor(max_workers=n_workers) as pool:
                for res in pool.map(_eval_one_instance, tasks):
                    results.append(res)
    total_s = time.perf_counter() - t0

    pos_rows = [r for r in results if not r["is_abstention"]]
    abs_rows = [r for r in results if r["is_abstention"]]

    def _avg(rows: list[dict[str, Any]], key: str) -> float:
        return sum(float(r[key]) for r in rows) / len(rows) if rows else 0.0

    by_type: dict[str, dict[str, Any]] = {}
    for qtype in sorted({r["question_type"] for r in pos_rows}):
        sub = [r for r in pos_rows if r["question_type"] == qtype]
        by_type[qtype] = {
            "count": len(sub),
            "recall_at_5_default": round(_avg(sub, "recall_at_5_default"), 4),
            "recall_at_5_min0": round(_avg(sub, "recall_at_5_min0"), 4),
            "chunk_recall_at_5_min0": round(_avg(sub, "chunk_recall_at_5_min0"), 4),
            "any_at_5_min0": round(_avg(sub, "any_at_5_min0"), 4),
        }

    r5_default = _avg(pos_rows, "recall_at_5_default")
    r5_min0 = _avg(pos_rows, "recall_at_5_min0")
    cr5_default = _avg(pos_rows, "chunk_recall_at_5_default")
    cr5_min0 = _avg(pos_rows, "chunk_recall_at_5_min0")
    abs_rate = sum(1 for r in abs_rows if r["abstained_default"]) / len(abs_rows) if abs_rows else 0.0

    return {
        "suite": "longmemeval_s",
        "mode": "hybrid" if (hybrid or embed_url) else "lexical",
        "kura_bin": str(bin_path),
        "total_instances": len(results),
        "positive_instances": len(pos_rows),
        "abstention_instances": len(abs_rows),
        "total_chunks_saved": sum(int(r["saved_chunks"]) for r in results),
        "recall_at_5_default": round(r5_default, 4),
        "recall_at_5_min0": round(r5_min0, 4),
        "chunk_recall_at_5_default": round(cr5_default, 4),
        "chunk_recall_at_5_min0": round(cr5_min0, 4),
        "any_at_5_default": round(_avg(pos_rows, "any_at_5_default"), 4),
        "any_at_5_min0": round(_avg(pos_rows, "any_at_5_min0"), 4),
        "abstention_rate_default": round(abs_rate, 4),
        "by_question_type": by_type,
        "query_latency_default": latency_stats([float(r["lat_default_ms"]) for r in results]),
        "query_latency_min0": latency_stats([float(r["lat_min0_ms"]) for r in results]),
        "total_embed_sync_seconds": round(sum(float(r["embed_sync_s"]) for r in results), 3),
        "elapsed_seconds": round(total_s, 3),
        "workers": n_workers,
        "trigger_longmemeval_default": r5_default < 0.80,
        "trigger_longmemeval_min0": r5_min0 < 0.80,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run LongMemEval-S Tier 2 benchmark against kura.")
    parser.add_argument("--limit", type=int, default=0, help="Optional instance limit (0=full 500)")
    parser.add_argument("--all-abs", action="store_true", help="Include all 30 _abs instances when --limit > 0")
    parser.add_argument("--workers", type=int, default=0, help="Parallel worker count (0=auto)")
    parser.add_argument("--hybrid", action="store_true", help="Enable local ONNX MiniLM vector hybrid mode")
    parser.add_argument("--embed-url", default=None, help="External embedder URL (implies --hybrid)")
    parser.add_argument("--kura-bin", default=None, help="Path to kura binary")
    parser.add_argument("--out", default=None, help="Optional path to write JSON report")
    parser.add_argument("--json", action="store_true", help="Print JSON output only")
    args = parser.parse_args(argv)

    bin_path = resolve_kura_bin(args.kura_bin)
    report = run_longmemeval(
        bin_path,
        limit=args.limit,
        include_all_abs=args.all_abs,
        workers=(args.workers if args.workers > 0 else None),
        hybrid=(args.hybrid or bool(args.embed_url)),
        embed_url=args.embed_url,
    )
    if args.out:
        write_json_atomic(Path(args.out), report)
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(
            f"[LongMemEval-S:{report['mode']}] n={report['total_instances']} (pos={report['positive_instances']}, "
            f"abs={report['abstention_instances']}) chunks={report['total_chunks_saved']} "
            f"R@5(min0)={report['recall_at_5_min0']:.4f} R@5(def=0.5)={report['recall_at_5_default']:.4f} "
            f"Abstain(def)={report['abstention_rate_default']:.4f} "
            f"p50={report['query_latency_default']['p50_ms']:.1f}ms elapsed={report['elapsed_seconds']:.1f}s"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
