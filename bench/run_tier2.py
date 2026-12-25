"""Unified Tier 2 Public External Benchmark runner and Architectural Trigger evaluator."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from contextlib import nullcontext
from pathlib import Path
from typing import Any

from bench.common import CACHE_DIR, resolve_kura_bin, write_json_atomic
from bench.embed_server import LocalEmbedServer
from bench.run_beir import BEIR_REFS, run_beir_suite
from bench.run_longmemeval import run_longmemeval
from bench.run_memoryagentbench import run_memoryagentbench


def compute_architectural_trigger(
    beir_report: dict[str, Any] | None,
    lme_report: dict[str, Any] | None,
) -> dict[str, Any]:
    """Evaluate SPEC Section 5 M2 Architectural Trigger rules."""
    scifact_ndcg10 = None
    nfcorpus_ndcg10 = None
    scifact_gap = None
    nfcorpus_gap = None
    max_beir_gap = None
    trigger_beir = False

    if beir_report and "datasets" in beir_report:
        ds = beir_report["datasets"]
        if "scifact" in ds:
            scifact_ndcg10 = float(ds["scifact"]["ndcg_at_10"])
            scifact_gap = (BEIR_REFS["scifact"]["hybrid_ref"] - scifact_ndcg10) / BEIR_REFS["scifact"]["hybrid_ref"]
        if "nfcorpus" in ds:
            nfcorpus_ndcg10 = float(ds["nfcorpus"]["ndcg_at_10"])
            nfcorpus_gap = (BEIR_REFS["nfcorpus"]["hybrid_ref"] - nfcorpus_ndcg10) / BEIR_REFS["nfcorpus"]["hybrid_ref"]
        gaps = [g for g in (scifact_gap, nfcorpus_gap) if g is not None]
        if gaps:
            max_beir_gap = max(gaps)
            trigger_beir = max_beir_gap > 0.15

    lme_r5_default = None
    lme_r5_min0 = None
    trigger_lme = False
    if lme_report:
        lme_r5_default = float(lme_report["recall_at_5_default"])
        lme_r5_min0 = float(lme_report["recall_at_5_min0"])
        trigger_lme = lme_r5_default < 0.80

    triggered = trigger_beir or trigger_lme
    reasons: list[str] = []
    if trigger_lme:
        reasons.append(f"longmemeval_recall_at_5_default={lme_r5_default:.4f} < 0.80")
    if trigger_beir:
        reasons.append(f"beir_max_rel_gap={max_beir_gap:.4f} > 0.15")

    return {
        "triggered": triggered,
        "trigger_longmemeval": trigger_lme,
        "trigger_longmemeval_min0": (lme_r5_min0 < 0.80) if lme_r5_min0 is not None else False,
        "trigger_beir": trigger_beir,
        "longmemeval_lexical_recall_at_5_default": lme_r5_default,
        "longmemeval_lexical_recall_at_5_min0": lme_r5_min0,
        "scifact_ndcg10": scifact_ndcg10,
        "nfcorpus_ndcg10": nfcorpus_ndcg10,
        "scifact_rel_gap_vs_hybrid": round(scifact_gap, 4) if scifact_gap is not None else None,
        "nfcorpus_rel_gap_vs_hybrid": round(nfcorpus_gap, 4) if nfcorpus_gap is not None else None,
        "beir_max_rel_gap_vs_hybrid": round(max_beir_gap, 4) if max_beir_gap is not None else None,
        "reasons": reasons,
        "recommendation": (
            "TRIGGERED: execute conditional local vector hybrid branch in M4"
            if triggered
            else "NOT TRIGGERED: stay pure lexical BM25+ in M4"
        ),
    }


def _print_beir(tag: str, beir_report: dict[str, Any]) -> None:
    for name, res in beir_report["datasets"].items():
        print(
            f"BEIR/{name}({tag}): nDCG@10={res['ndcg_at_10']:.4f} "
            f"(Lucene={res['lucene_bm25_ref']:.3f}, Hybrid={res['hybrid_ref']:.3f}, "
            f"gap={res['rel_gap_vs_hybrid']:.2%}) "
            f"R@10={res['recall_at_10']:.4f} MRR@10={res['mrr_at_10']:.4f} "
            f"empty={res['empty_results']}/{res['queries_evaluated']}"
        )


def _print_lme(tag: str, lme_report: dict[str, Any]) -> None:
    print(
        f"LongMemEval-S({tag}): n={lme_report['total_instances']} "
        f"R@5(def=0.5)={lme_report['recall_at_5_default']:.4f} "
        f"R@5(min0)={lme_report['recall_at_5_min0']:.4f} "
        f"Abstain(def)={lme_report['abstention_rate_default']:.4f}"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run all Tier 2 public external benchmarks.")
    parser.add_argument("--kura-bin", default=None, help="Path to kura binary")
    parser.add_argument("--beir-min-score", type=float, default=0.0, help="min_score for BEIR /api/search")
    parser.add_argument("--beir-limit", type=int, default=0, help="Optional query limit per BEIR dataset")
    parser.add_argument("--lme-limit", type=int, default=0, help="Optional instance limit for LongMemEval-S")
    parser.add_argument("--lme-workers", type=int, default=0, help="Worker count for LongMemEval-S")
    parser.add_argument(
        "--mab-splits",
        default="factconsolidation_sh_6k,factconsolidation_sh_32k",
        help="Comma-separated MemoryAgentBench splits",
    )
    parser.add_argument("--mab-limit", type=int, default=0, help="Optional question limit per MAB split")
    parser.add_argument("--hybrid", action="store_true", help="Also run triggered local vector hybrid comparison")
    parser.add_argument("--hybrid-only", action="store_true", help="Run only local vector hybrid BEIR + LongMemEval-S")
    parser.add_argument("--embed-url", default=None, help="External embedder URL (implies --hybrid)")
    parser.add_argument("--skip-beir", action="store_true", help="Skip BEIR suite")
    parser.add_argument("--skip-longmemeval", action="store_true", help="Skip LongMemEval-S suite")
    parser.add_argument("--skip-mab", action="store_true", help="Skip MemoryAgentBench suite")
    parser.add_argument(
        "--out",
        default=str(CACHE_DIR / "tier2_report.json"),
        help="Path to write JSON summary report",
    )
    parser.add_argument("--json", action="store_true", help="Print JSON output only")
    args = parser.parse_args(argv)

    bin_path = resolve_kura_bin(args.kura_bin)
    workers = args.lme_workers if args.lme_workers > 0 else None
    beir_report = None
    lme_report = None
    mab_report = None

    if not args.hybrid_only:
        if not args.skip_beir:
            beir_report = run_beir_suite(bin_path, min_score=args.beir_min_score, limit=args.beir_limit)
        if not args.skip_longmemeval:
            lme_report = run_longmemeval(bin_path, limit=args.lme_limit, workers=workers)
        if not args.skip_mab:
            splits = [s.strip() for s in args.mab_splits.split(",") if s.strip()]
            mab_report = run_memoryagentbench(bin_path, splits=splits, limit=args.mab_limit)

    trigger = compute_architectural_trigger(beir_report, lme_report)
    hybrid_report: dict[str, Any] | None = None
    want_hybrid = args.hybrid_only or ((args.hybrid or bool(args.embed_url)) and (trigger["triggered"] or args.skip_longmemeval))
    if want_hybrid:
        ctx = LocalEmbedServer() if not args.embed_url else nullcontext(None)
        with ctx as srv_emb:
            active_url = args.embed_url or (srv_emb.url if srv_emb is not None else None)
            h_beir = None
            h_lme = None
            if not args.skip_beir:
                h_beir = run_beir_suite(
                    bin_path,
                    min_score=args.beir_min_score,
                    limit=args.beir_limit,
                    hybrid=True,
                    embed_url=active_url,
                )
            if not args.skip_longmemeval:
                h_lme = run_longmemeval(
                    bin_path,
                    limit=args.lme_limit,
                    workers=workers,
                    hybrid=True,
                    embed_url=active_url,
                )
            hybrid_report = {"beir": h_beir, "longmemeval_s": h_lme}

    report: dict[str, Any] = {
        "tier": 2,
        "timestamp_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "kura_bin": str(bin_path),
        "beir": beir_report,
        "longmemeval_s": lme_report,
        "memoryagentbench": mab_report,
        "architectural_trigger": trigger,
        "hybrid_comparison": hybrid_report,
    }
    if args.out:
        write_json_atomic(Path(args.out), report)

    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print("=== Tier 2 Public External Benchmarks ===")
        if beir_report:
            _print_beir("lexical", beir_report)
        if lme_report:
            _print_lme("lexical", lme_report)
        if mab_report:
            print(
                f"MemoryAgentBench(Conflict_Resolution): "
                f"top1={mab_report['overall_top1_acc']:.4f} "
                f"stale_leaks={mab_report['total_stale_fact_leaks']}"
            )
        if not args.hybrid_only:
            print(
                f"Architectural Trigger: triggered={trigger['triggered']} "
                f"(longmemeval={trigger['trigger_longmemeval']}, beir={trigger['trigger_beir']}) "
                f"-> {trigger['recommendation']}"
            )
        if hybrid_report:
            if hybrid_report["beir"]:
                _print_beir("hybrid", hybrid_report["beir"])
            if hybrid_report["longmemeval_s"]:
                _print_lme("hybrid", hybrid_report["longmemeval_s"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
