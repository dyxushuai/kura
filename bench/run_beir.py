"""BEIR (SciFact, NFCorpus) Tier 2 retrieval benchmark driving real kura binary."""

from __future__ import annotations

import argparse
import csv
import json
import sys
import tempfile
import time
from contextlib import nullcontext
from pathlib import Path
from typing import Any

from bench.common import (
    CACHE_DIR,
    TODAY,
    KuraServer,
    ensure_downloaded,
    escape_markdown_body,
    extract_zip,
    init_wiki_root,
    latency_stats,
    make_safe_doc_id,
    mrr_at_k,
    ndcg_at_k,
    recall_at_k,
    resolve_kura_bin,
    run_kura_cli,
    sanitize_bench_text,
    write_json_atomic,
    yaml_quote,
)
from bench.embed_server import LocalEmbedServer

BEIR_URLS: dict[str, str] = {
    "scifact": "https://public.ukp.informatik.tu-darmstadt.de/thakur/BEIR/datasets/scifact.zip",
    "nfcorpus": "https://public.ukp.informatik.tu-darmstadt.de/thakur/BEIR/datasets/nfcorpus.zip",
}

# Published BEIR baselines (Thakur et al., 2021): Lucene BM25 and BM25+CE (hybrid_ref).
BEIR_REFS: dict[str, dict[str, float]] = {
    "scifact": {"lucene_bm25": 0.665, "hybrid_ref": 0.688},
    "nfcorpus": {"lucene_bm25": 0.325, "hybrid_ref": 0.350},
}


def ensure_beir_dataset(name: str) -> Path:
    """Download and extract a BEIR dataset into .cache/bench/beir/<name>."""
    if name not in BEIR_URLS:
        raise ValueError(f"unsupported BEIR dataset: {name}")
    beir_dir = CACHE_DIR / "beir"
    zip_path = ensure_downloaded(BEIR_URLS[name], beir_dir / f"{name}.zip", min_bytes=100_000)
    ds_dir = beir_dir / name
    return extract_zip(zip_path, ds_dir, ["corpus.jsonl", "queries.jsonl", "qrels/test.tsv"])


def load_beir_data(ds_dir: Path) -> tuple[list[dict[str, str]], dict[str, str], dict[str, dict[str, int]]]:
    """Load corpus, queries, and test qrels from extracted BEIR directory."""
    corpus: list[dict[str, str]] = []
    with (ds_dir / "corpus.jsonl").open("r", encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            obj = json.loads(line)
            corpus.append({
                "id": str(obj["_id"]),
                "title": str(obj.get("title") or ""),
                "text": str(obj.get("text") or ""),
            })

    queries: dict[str, str] = {}
    with (ds_dir / "queries.jsonl").open("r", encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            obj = json.loads(line)
            queries[str(obj["_id"])] = str(obj.get("text") or "")

    qrels: dict[str, dict[str, int]] = {}
    with (ds_dir / "qrels" / "test.tsv").open("r", encoding="utf-8") as fh:
        reader = csv.reader(fh, delimiter="\t")
        header = next(reader, None)
        if header and header[0].lower() not in {"query-id", "qid", "query_id"}:
            # No header row; parse first row as data.
            if len(header) >= 3 and int(header[2]) > 0:
                qrels.setdefault(header[0], {})[header[1]] = int(header[2])
        for row in reader:
            if len(row) < 3:
                continue
            qid, cid, score = row[0], row[1], int(row[2])
            if score > 0:
                qrels.setdefault(qid, {})[cid] = score
    return corpus, queries, qrels


def materialize_beir_wiki(root: Path, name: str, corpus: list[dict[str, str]]) -> dict[str, str]:
    """Write BEIR corpus into notes/*.md and return kura_doc_id -> beir_corpus_id map."""
    init_wiki_root(root, title=f"BEIR {name}")
    id_map: dict[str, str] = {}
    notes_dir = root / "notes"
    for idx, doc in enumerate(corpus):
        raw_id = doc["id"]
        kura_id = make_safe_doc_id(name, idx, raw_id)
        id_map[kura_id] = raw_id
        title = sanitize_bench_text(doc["title"] or raw_id).strip() or raw_id
        body = escape_markdown_body(sanitize_bench_text(doc["text"])) or title
        md = (
            "---\n"
            f"id: {kura_id}\n"
            f"title: {yaml_quote(title)}\n"
            "kind: note\n"
            "domain: notes\n"
            "status: active\n"
            "confidence: high\n"
            f"updated: {TODAY}\n"
            "tags: [beir]\n"
            "---\n\n"
            f"{body}\n"
        )
        (notes_dir / f"{kura_id}.md").write_text(md, encoding="utf-8")
    return id_map


def evaluate_beir_dataset(
    name: str,
    bin_path: Path,
    *,
    top: int = 10,
    min_score: float = 0.0,
    limit: int = 0,
    embed_url: str | None = None,
) -> dict[str, Any]:
    """Index a BEIR corpus with kura and evaluate over persistent HTTP /api/search."""
    ds_dir = ensure_beir_dataset(name)
    corpus, queries, qrels = load_beir_data(ds_dir)
    test_qids = [qid for qid in qrels if qid in queries and qrels[qid]]
    if limit > 0:
        test_qids = test_qids[:limit]

    with tempfile.TemporaryDirectory(prefix=f"kura-beir-{name}-") as td:
        root = Path(td) / "wiki"
        t0 = time.perf_counter()
        id_map = materialize_beir_wiki(root, name, corpus)
        materialize_s = time.perf_counter() - t0

        t_sync = time.perf_counter()
        sync_proc = run_kura_cli(
            bin_path,
            ["sync-index", "--root", str(root), "--json"],
            timeout=600.0,
        )
        sync_s = time.perf_counter() - t_sync
        sync_stats = json.loads(sync_proc.stdout)

        ndcgs: list[float] = []
        recalls: list[float] = []
        mrrs: list[float] = []
        lat_ms: list[float] = []
        empty_results = 0
        partial_top10 = 0
        embed_sync_s = 0.0

        extra_env = {"KURA_EMBED_URL": embed_url} if embed_url else None
        with KuraServer(bin_path, root, timeout=300.0, extra_env=extra_env) as srv:
            if embed_url:
                t_emb = time.perf_counter()
                srv.embed_sync(kind="doc")
                embed_sync_s = time.perf_counter() - t_emb
            # Warmup connection with first query without recording timing.
            if test_qids:
                _ = srv.search(queries[test_qids[0]], top=top, min_score=min_score)
            for qid in test_qids:
                qtext = queries[qid]
                t_q = time.perf_counter()
                resp = srv.search(qtext, top=top, min_score=min_score)
                lat_ms.append((time.perf_counter() - t_q) * 1000.0)

                hits = resp.get("results", [])
                if not hits:
                    empty_results += 1
                if len(hits) < top:
                    partial_top10 += 1
                ranked_beir_ids = [id_map.get(h["id"], h["id"]) for h in hits]
                rel_dict = qrels[qid]
                rel_set = {cid for cid, r in rel_dict.items() if r > 0}
                ndcgs.append(ndcg_at_k(rel_dict, ranked_beir_ids, k=10))
                recalls.append(recall_at_k(rel_set, ranked_beir_ids, k=10))
                mrrs.append(mrr_at_k(rel_set, ranked_beir_ids, k=10))

    n_q = len(test_qids)
    ndcg10 = sum(ndcgs) / n_q if n_q else 0.0
    recall10 = sum(recalls) / n_q if n_q else 0.0
    mrr10 = sum(mrrs) / n_q if n_q else 0.0
    refs = BEIR_REFS[name]
    rel_gap = (refs["hybrid_ref"] - ndcg10) / refs["hybrid_ref"]

    return {
        "dataset": name,
        "mode": "hybrid" if embed_url else "lexical",
        "corpus_docs": len(corpus),
        "queries_evaluated": n_q,
        "min_score": min_score,
        "top": top,
        "ndcg_at_10": round(ndcg10, 4),
        "recall_at_10": round(recall10, 4),
        "mrr_at_10": round(mrr10, 4),
        "lucene_bm25_ref": refs["lucene_bm25"],
        "hybrid_ref": refs["hybrid_ref"],
        "delta_vs_lucene_bm25": round(ndcg10 - refs["lucene_bm25"], 4),
        "rel_gap_vs_hybrid": round(rel_gap, 4),
        "empty_results": empty_results,
        "partial_top10_queries": partial_top10,
        "materialize_seconds": round(materialize_s, 3),
        "sync_seconds": round(sync_s, 3),
        "embed_sync_seconds": round(embed_sync_s, 3),
        "db_bytes": sync_stats.get("db_bytes", 0),
        "query_latency": latency_stats(lat_ms),
    }


def run_beir_suite(
    bin_path: Path,
    *,
    datasets: list[str] | None = None,
    min_score: float = 0.0,
    top: int = 10,
    limit: int = 0,
    hybrid: bool = False,
    embed_url: str | None = None,
) -> dict[str, Any]:
    """Run BEIR SciFact and NFCorpus benchmarks and summarize trigger metrics."""
    targets = datasets or ["scifact", "nfcorpus"]
    results: dict[str, Any] = {}
    ctx = LocalEmbedServer() if (hybrid and not embed_url) else nullcontext(None)
    with ctx as srv_emb:
        active_url = embed_url or (srv_emb.url if srv_emb is not None else None)
        for name in targets:
            results[name] = evaluate_beir_dataset(
                name,
                bin_path,
                top=top,
                min_score=min_score,
                limit=limit,
                embed_url=active_url,
            )
    max_gap = max(r["rel_gap_vs_hybrid"] for r in results.values()) if results else 0.0
    return {
        "suite": "beir",
        "mode": "hybrid" if (hybrid or embed_url) else "lexical",
        "kura_bin": str(bin_path),
        "datasets": results,
        "max_rel_gap_vs_hybrid": round(max_gap, 4),
        "trigger_beir": max_gap > 0.15,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run BEIR Tier 2 benchmark against kura.")
    parser.add_argument("--datasets", default="scifact,nfcorpus", help="Comma-separated datasets (scifact,nfcorpus)")
    parser.add_argument("--min-score", type=float, default=0.0, help="min_score for /api/search")
    parser.add_argument("--top", type=int, default=10, help="Top-K results per query")
    parser.add_argument("--limit", type=int, default=0, help="Optional query limit per dataset (0=full)")
    parser.add_argument("--hybrid", action="store_true", help="Enable local ONNX MiniLM vector hybrid mode")
    parser.add_argument("--embed-url", default=None, help="External embedder URL (implies --hybrid)")
    parser.add_argument("--kura-bin", default=None, help="Path to kura binary")
    parser.add_argument("--out", default=None, help="Optional path to write JSON report")
    parser.add_argument("--json", action="store_true", help="Print JSON output only")
    args = parser.parse_args(argv)

    bin_path = resolve_kura_bin(args.kura_bin)
    ds_list = [d.strip() for d in args.datasets.split(",") if d.strip()]
    report = run_beir_suite(
        bin_path,
        datasets=ds_list,
        min_score=args.min_score,
        top=args.top,
        limit=args.limit,
        hybrid=(args.hybrid or bool(args.embed_url)),
        embed_url=args.embed_url,
    )
    if args.out:
        write_json_atomic(Path(args.out), report)
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        for name, res in report["datasets"].items():
            print(
                f"[BEIR:{name}] n={res['queries_evaluated']} docs={res['corpus_docs']} "
                f"nDCG@10={res['ndcg_at_10']:.4f} (Lucene={res['lucene_bm25_ref']:.3f}, "
                f"Hybrid={res['hybrid_ref']:.3f}, gap={res['rel_gap_vs_hybrid']:.2%}) "
                f"R@10={res['recall_at_10']:.4f} MRR@10={res['mrr_at_10']:.4f} "
                f"empty={res['empty_results']} partial={res['partial_top10_queries']} "
                f"sync={res['sync_seconds']:.2f}s p50={res['query_latency']['p50_ms']:.1f}ms"
            )
    return 0


if __name__ == "__main__":
    sys.exit(main())
