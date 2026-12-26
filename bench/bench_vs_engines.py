#!/usr/bin/env python3
"""Fair interleaved 3-way benchmark: kura vs Apache Lucene 10.1 vs LanceDB.

Run with the isolated LanceDB venv:
  .cache/bench/venv/bin/python -m bench.bench_vs_engines --workloads scifact,nfcorpus,scale_25k
"""

from __future__ import annotations

import argparse
import statistics
from pathlib import Path
from typing import Any

from bench.bench_engines_data import prepare_beir_workload, prepare_scale_workload
from bench.bench_engines_runners import (
    KuraDirectBenchSession,
    KuraHttpBenchSession,
    LanceBenchSession,
    LuceneBenchSession,
    compile_lucene,
)
from bench.common import CACHE_DIR, ndcg_at_k, recall_at_k, resolve_kura_bin, write_json_atomic


def _eval_quality(wl: dict[str, Any], hits_list: list[list[str]], mode: str) -> tuple[float, float]:
    qrels = wl.get("qrels") or {}
    vec_gt = wl.get("vec_gt") or {}
    queries = wl["queries"]
    if qrels:
        ndcgs = [ndcg_at_k(qrels[q[0]], hits_list[i], 10) for i, q in enumerate(queries) if qrels.get(q[0])]
        recs = [recall_at_k(set(qrels[q[0]].keys()), hits_list[i], 10) for i, q in enumerate(queries) if qrels.get(q[0])]
        return (sum(ndcgs) / max(1, len(ndcgs)), sum(recs) / max(1, len(recs)))
    if mode == "vec" and vec_gt:
        recs = [recall_at_k(set(vec_gt[q[0]]), hits_list[i], 10) for i, q in enumerate(queries)]
        return (0.0, sum(recs) / max(1, len(recs)))
    return (0.0, 0.0)


def _summarize_runs(rounds: list[dict[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {"runs": len(rounds), "errors": sum(r.get("errors", 0) for r in rounds)}
    for k in ("p50_ms", "p95_ms", "p99_ms", "qps", "wall_ms"):
        vs = [float(r[k]) for r in rounds]
        out[k] = round(statistics.median(vs), 4)
        out[f"{k}_range"] = [round(min(vs), 4), round(max(vs), 4)]
    for k in ("ndcg10", "recall10", "rss_mb", "hwm_mb"):
        if k in rounds[0]:
            out[k] = round(statistics.median([float(r[k]) for r in rounds]), 4)
    return out


def run_workload(wl: dict[str, Any], engines: list[str], kura_bin: Path, cp: str, work_dir: Path, rounds: int, top: int) -> dict[str, Any]:
    wname = wl["name"]
    sessions: dict[str, Any] = {}
    try:
        for eng in engines:
            if eng == "kura":
                s = KuraDirectBenchSession(wl, kura_bin, work_dir / f"{wname}_kura", top)
            elif eng == "kura-http":
                s = KuraHttpBenchSession(wl, kura_bin, work_dir / f"{wname}_kura_http", top)
            elif eng == "lucene":
                s = LuceneBenchSession(wl, work_dir / f"{wname}_lucene", cp, top)
            elif eng == "lancedb":
                s = LanceBenchSession(wl, work_dir / f"{wname}_lancedb", top, use_ivf=wname.startswith("scale_"))
            else:
                raise ValueError(f"unknown engine: {eng}")
            s.open()
            sessions[eng] = s

        per_eng: dict[str, dict[str, list[dict[str, Any]]]] = {e: {m: [] for m in sessions[e].modes()} for e in engines}
        # Interleave rounds in rotated engine order so drift/cache/thermal noise affects all engines equally.
        for r in range(rounds):
            order = engines[r % len(engines) :] + engines[: r % len(engines)]
            for eng in order:
                sess = sessions[eng]
                for mode in sess.modes():
                    rr = sess.run_round(mode, keep_hits=(r == 0))
                    if r == 0:
                        ndcg, rec = _eval_quality(wl, rr["hits"], mode)
                        rr["ndcg10"], rr["recall10"] = ndcg, rec
                    else:
                        first = per_eng[eng][mode][0]
                        rr["ndcg10"], rr["recall10"] = first["ndcg10"], first["recall10"]
                    rr.pop("hits", None)
                    per_eng[eng][mode].append(rr)

        out_engines: dict[str, Any] = {}
        for eng in engines:
            sess = sessions[eng]
            eres: dict[str, Any] = {"build_ms": round(sess.build_ms, 2)}
            for mode, rlist in per_eng[eng].items():
                eres[mode] = _summarize_runs(rlist)
            for mode in ("lex", "vec"):
                if mode in per_eng[eng]:
                    eres[f"concurrent_{mode}_qps"] = sess.run_concurrent(mode)
            eres["update_p50_ms"] = sess.run_updates()
            rss, hwm = sess.mem_mb()
            eres["rss_mb"], eres["hwm_mb"] = rss, hwm
            out_engines[eng] = eres
            lex, vec, hyb = eres.get("lex", {}), eres.get("vec", {}), eres.get("hybrid", {})
            print(
                f"  [{eng:9s}] build={eres['build_ms']:8.1f}ms rss={hwm:6.1f}MB upd={eres['update_p50_ms']:6.2f}ms | "
                f"lex p50={lex.get('p50_ms', -1):6.3f}ms ({lex.get('qps', 0):7.0f} qps, c8={eres.get('concurrent_lex_qps', 0):7.0f}, ndcg={lex.get('ndcg10', 0):.4f}) | "
                f"vec p50={vec.get('p50_ms', -1):6.3f}ms ({vec.get('qps', 0):7.0f} qps, c8={eres.get('concurrent_vec_qps', 0):7.0f}, r10={vec.get('recall10', 0):.4f}) | "
                f"hyb p50={hyb.get('p50_ms', -1):6.3f}ms (ndcg={hyb.get('ndcg10', 0):.4f})",
                flush=True,
            )
        return {"docs": len(wl["docs"]), "queries": len(wl["queries"]), "engines": out_engines}
    finally:
        for s in sessions.values():
            s.close()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Interleaved 3-way benchmark: kura vs Apache Lucene 10.1 vs LanceDB")
    ap.add_argument("--workloads", default="scifact,nfcorpus,scale_25k")
    ap.add_argument("--rounds", type=int, default=5)
    ap.add_argument("--top", type=int, default=10)
    ap.add_argument("--kura-bin", default=None)
    ap.add_argument("--engines", default="kura,lucene,lancedb")
    ap.add_argument("--out", default=str(CACHE_DIR / "vs_engines.json"))
    args = ap.parse_args(argv)

    kura_bin = resolve_kura_bin(args.kura_bin)
    engines = [e.strip() for e in args.engines.split(",") if e.strip()]
    cp = compile_lucene() if "lucene" in engines else ""
    work_dir = CACHE_DIR / "vs_work"
    work_dir.mkdir(parents=True, exist_ok=True)

    report: dict[str, Any] = {"kura_bin": str(kura_bin), "rounds": args.rounds, "top": args.top, "workloads": {}}
    for wname in [w.strip() for w in args.workloads.split(",") if w.strip()]:
        if wname in ("scifact", "nfcorpus"):
            wl = prepare_beir_workload(wname, work_dir)
        elif wname.startswith("scale_"):
            raw_n = wname.split("_", 1)[1].lower()
            n_docs = int(raw_n[:-1]) * 1000 if raw_n.endswith("k") else int(raw_n)
            wl = prepare_scale_workload(n_docs, 300, work_dir)
        else:
            raise ValueError(f"unknown workload: {wname}")
        print(f"\n=== Workload: {wname} (docs={len(wl['docs'])}, queries={len(wl['queries'])}) ===", flush=True)
        report["workloads"][wname] = run_workload(wl, engines, kura_bin, cp, work_dir, args.rounds, args.top)

    write_json_atomic(Path(args.out), report)
    print(f"\nSaved report to {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
