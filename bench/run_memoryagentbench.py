"""MemoryAgentBench (Conflict_Resolution) Tier 2 benchmark driving real kura binary."""

from __future__ import annotations

import argparse
import json
import re
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from bench.common import (
    CACHE_DIR,
    KuraServer,
    ensure_downloaded,
    init_wiki_root,
    latency_stats,
    resolve_kura_bin,
    run_kura_cli,
    sanitize_bench_text,
    write_json_atomic,
)

MAB_CONFLICT_URL = (
    "https://datasets-server.huggingface.co/rows"
    "?dataset=ai-hyz%2FMemoryAgentBench&config=default&split=Conflict_Resolution&offset=0&length=20"
)

# General slot-extractor for FactConsolidation templates (<slot_prefix> <object>.).
FACT_SLOT_RE = re.compile(
    r"^(.+?\s+(?:"
    r"is(?:\s+located\s+in\s+the\s+\w+\s+of|\s+affiliated\s+with\s+the\s+\w+\s+of"
    r"|\s+associated\s+with\s+the\s+\w+\s+of|\s+a\s+citizen\s+of|\s+married\s+to"
    r"|\s+famous\s+for|\s+employed\s+by)?|"
    r"was\s+(?:born|founded|created|developed|performed|written|produced|educated"
    r"|broadcast|directed|discovered|invented|released)\s+(?:in\s+the\s+\w+\s+of|in|by|at)|"
    r"plays\s+the\s+position\s+of|died\s+in\s+the\s+\w+\s+of|"
    r"worked\s+in\s+the\s+\w+\s+of|works\s+in\s+the\s+\w+\s+of|"
    r"speaks\s+the\s+language\s+of|believed\s+in"
    r"))\s+(.+)\.$"
)


def ensure_mab_dataset() -> Path:
    """Download and cache MemoryAgentBench Conflict_Resolution split."""
    dest = CACHE_DIR / "memoryagentbench" / "conflict_resolution.json"
    return ensure_downloaded(MAB_CONFLICT_URL, dest, min_bytes=50_000, timeout=120.0)


def parse_fact_slot(line: str) -> tuple[str, str, str]:
    """Return (slot_key, object_value, clean_sentence) for a Conflict_Resolution fact line."""
    clean = sanitize_bench_text(re.sub(r"^\d+\.\s*", "", line.strip()))
    m = FACT_SLOT_RE.match(clean)
    if m:
        return m.group(1).strip(), m.group(2).strip(), clean
    # Fallback: treat whole sentence as immutable slot.
    return clean, "", clean


def _find_matching_slot(
    ans: str,
    slot_history: dict[str, list[tuple[str, str]]],
) -> tuple[str, list[tuple[str, str]]] | None:
    for skey, vals in slot_history.items():
        if vals and vals[-1][0] == ans:
            return skey, vals
    return None


def evaluate_mab_split(
    row: dict[str, Any],
    bin_path: Path,
    *,
    update_mode: str = "id_update",
    limit: int = 0,
) -> dict[str, Any]:
    """Ingest facts with explicit state updates and evaluate post-update retrieval."""
    source = str((row.get("metadata") or {}).get("source") or "unknown")
    raw_lines = [ln for ln in str(row["context"]).splitlines()[1:] if ln.strip()]
    questions: list[str] = [str(q) for q in row["questions"]]
    answers: list[list[str]] = [[str(a) for a in al] for al in row["answers"]]
    if limit > 0:
        questions = questions[:limit]
        answers = answers[:limit]

    slot_history: dict[str, list[tuple[str, str]]] = {}
    slot_to_mem_id: dict[str, str] = {}
    creates = 0
    updates = 0

    with tempfile.TemporaryDirectory(prefix=f"kura-mab-{source}-") as td:
        root = Path(td) / "wiki"
        init_wiki_root(root, title=f"MAB {source}")

        t_ingest0 = time.perf_counter()
        if update_mode == "id_update":
            # Drive CLI `kura memory save` directly when corpus size is modest;
            # fall back to persistent HTTP save if >1500 ops to keep runtime fast.
            use_cli = len(raw_lines) <= 800
            if use_cli:
                for line in raw_lines:
                    skey, obj_val, sentence = parse_fact_slot(line)
                    slot_history.setdefault(skey, []).append((obj_val, sentence))
                    existing_id = slot_to_mem_id.get(skey)
                    if existing_id:
                        proc = run_kura_cli(
                            bin_path,
                            [
                                "memory", "save", "--root", str(root),
                                "--id", existing_id, "--scope", "global",
                                "--kind", "fact", "--text", sentence, "--force", "--json",
                            ],
                        )
                        resp = json.loads(proc.stdout)
                        slot_to_mem_id[skey] = str(resp["id"])
                        updates += 1
                    else:
                        proc = run_kura_cli(
                            bin_path,
                            [
                                "memory", "save", "--root", str(root),
                                "--scope", "global", "--kind", "fact",
                                "--text", sentence, "--force", "--json",
                            ],
                        )
                        resp = json.loads(proc.stdout)
                        slot_to_mem_id[skey] = str(resp["id"])
                        creates += 1
            else:
                with KuraServer(bin_path, root, timeout=60.0) as srv:
                    for line in raw_lines:
                        skey, obj_val, sentence = parse_fact_slot(line)
                        slot_history.setdefault(skey, []).append((obj_val, sentence))
                        existing_id = slot_to_mem_id.get(skey)
                        payload: dict[str, Any] = {
                            "scope": "global",
                            "kind": "fact",
                            "text": sentence,
                            "force": True,
                        }
                        if existing_id:
                            payload["id"] = existing_id
                            updates += 1
                        else:
                            creates += 1
                        st, resp = srv.memory_save(payload)
                        if st != 200:
                            raise RuntimeError(f"memory_save failed ({st}): {resp}")
                        slot_to_mem_id[skey] = str(resp["id"])
        elif update_mode == "forget_save":
            for line in raw_lines:
                skey, obj_val, sentence = parse_fact_slot(line)
                slot_history.setdefault(skey, []).append((obj_val, sentence))
                existing_id = slot_to_mem_id.get(skey)
                if existing_id:
                    run_kura_cli(
                        bin_path,
                        ["memory", "forget", existing_id, "--root", str(root), "--json"],
                    )
                    updates += 1
                else:
                    creates += 1
                proc = run_kura_cli(
                    bin_path,
                    [
                        "memory", "save", "--root", str(root),
                        "--scope", "global", "--kind", "fact",
                        "--text", sentence, "--force", "--json",
                    ],
                )
                resp = json.loads(proc.stdout)
                slot_to_mem_id[skey] = str(resp["id"])
        else:
            raise ValueError(f"unknown update_mode: {update_mode}")
        ingest_s = time.perf_counter() - t_ingest0

        top1_mem = 0
        top5_mem = 0
        top1_recall = 0
        stale_leaks = 0
        updated_questions = 0
        lat_mem_ms: list[float] = []
        lat_rec_ms: list[float] = []

        with KuraServer(bin_path, root, timeout=60.0) as srv:
            # Warm index once before timing queries.
            if questions:
                _ = srv.memory_search(questions[0], top=5, min_score=0.0)
            for qtext, ans_list in zip(questions, answers):
                gold = ans_list[0] if ans_list else ""
                gold_low = gold.lower()
                slot_match = _find_matching_slot(gold, slot_history)
                stale_sentences: set[str] = set()
                if slot_match is not None:
                    _, hist = slot_match
                    if len(hist) > 1:
                        updated_questions += 1
                        stale_sentences = {sent for _, sent in hist[:-1]}

                t0 = time.perf_counter()
                mresp = srv.memory_search(qtext, top=5, min_score=0.0)
                lat_mem_ms.append((time.perf_counter() - t0) * 1000.0)
                mhits = mresp.get("results", [])

                t1 = time.perf_counter()
                rresp = srv.recall(qtext, top_memories=5, top_wiki=0)
                lat_rec_ms.append((time.perf_counter() - t1) * 1000.0)
                rhits = rresp.get("memories", [])

                if mhits and gold_low in str(mhits[0].get("text", "")).lower():
                    top1_mem += 1
                if any(gold_low in str(h.get("text", "")).lower() for h in mhits[:5]):
                    top5_mem += 1
                if rhits and gold_low in str(rhits[0].get("text", "")).lower():
                    top1_recall += 1

                if stale_sentences:
                    returned_texts = {str(h.get("text", "")) for h in mhits} | {
                        str(h.get("text", "")) for h in rhits
                    }
                    if returned_texts & stale_sentences:
                        stale_leaks += 1

    n_q = len(questions)
    return {
        "split": source,
        "update_mode": update_mode,
        "total_facts_processed": len(raw_lines),
        "unique_slots": creates,
        "state_updates": updates,
        "questions_evaluated": n_q,
        "updated_slot_questions": updated_questions,
        "post_update_top1_acc": round(top1_mem / n_q, 4) if n_q else 0.0,
        "post_update_top5_acc": round(top5_mem / n_q, 4) if n_q else 0.0,
        "recall_endpoint_top1_acc": round(top1_recall / n_q, 4) if n_q else 0.0,
        "stale_fact_leaks": stale_leaks,
        "stale_fact_leak_rate": round(stale_leaks / updated_questions, 4) if updated_questions else 0.0,
        "ingest_seconds": round(ingest_s, 3),
        "memory_search_latency": latency_stats(lat_mem_ms),
        "recall_latency": latency_stats(lat_rec_ms),
    }


def run_memoryagentbench(
    bin_path: Path,
    *,
    splits: list[str] | None = None,
    limit: int = 0,
) -> dict[str, Any]:
    """Run MemoryAgentBench Conflict_Resolution evaluations."""
    ds_path = ensure_mab_dataset()
    raw = json.loads(ds_path.read_text(encoding="utf-8"))
    rows_by_source = {
        str(r["row"]["metadata"]["source"]): r["row"]
        for r in raw.get("rows", [])
    }
    target_splits = splits or ["factconsolidation_sh_6k", "factconsolidation_sh_32k"]
    results: dict[str, Any] = {}
    for sp in target_splits:
        if sp not in rows_by_source:
            raise ValueError(f"split {sp!r} not found in Conflict_Resolution ({list(rows_by_source)})")
        results[sp] = evaluate_mab_split(rows_by_source[sp], bin_path, update_mode="id_update", limit=limit)

    # Also verify forget+save lifecycle suppression on sh_6k explicitly.
    forget_check = evaluate_mab_split(
        rows_by_source["factconsolidation_sh_6k"],
        bin_path,
        update_mode="forget_save",
        limit=limit,
    )
    overall_acc = (
        sum(r["post_update_top1_acc"] * r["questions_evaluated"] for r in results.values())
        / max(1, sum(r["questions_evaluated"] for r in results.values()))
    )
    total_leaks = sum(r["stale_fact_leaks"] for r in results.values()) + forget_check["stale_fact_leaks"]
    return {
        "suite": "memoryagentbench_conflict_resolution",
        "kura_bin": str(bin_path),
        "splits": results,
        "forget_save_check": forget_check,
        "overall_top1_acc": round(overall_acc, 4),
        "total_stale_fact_leaks": total_leaks,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run MemoryAgentBench Conflict_Resolution against kura.")
    parser.add_argument(
        "--splits",
        default="factconsolidation_sh_6k,factconsolidation_sh_32k",
        help="Comma-separated Conflict_Resolution source splits",
    )
    parser.add_argument("--limit", type=int, default=0, help="Optional question limit per split")
    parser.add_argument("--kura-bin", default=None, help="Path to kura binary")
    parser.add_argument("--out", default=None, help="Optional path to write JSON report")
    parser.add_argument("--json", action="store_true", help="Print JSON output only")
    args = parser.parse_args(argv)

    bin_path = resolve_kura_bin(args.kura_bin)
    split_list = [s.strip() for s in args.splits.split(",") if s.strip()]
    report = run_memoryagentbench(bin_path, splits=split_list, limit=args.limit)
    if args.out:
        write_json_atomic(Path(args.out), report)
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        for sp, res in report["splits"].items():
            print(
                f"[MAB:{sp}] n={res['questions_evaluated']} slots={res['unique_slots']} "
                f"updates={res['state_updates']} top1={res['post_update_top1_acc']:.4f} "
                f"top5={res['post_update_top5_acc']:.4f} recall_top1={res['recall_endpoint_top1_acc']:.4f} "
                f"stale_leaks={res['stale_fact_leaks']} ingest={res['ingest_seconds']:.2f}s"
            )
        fc = report["forget_save_check"]
        print(
            f"[MAB:sh_6k:forget_save] top1={fc['post_update_top1_acc']:.4f} "
            f"stale_leaks={fc['stale_fact_leaks']} ingest={fc['ingest_seconds']:.2f}s"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
