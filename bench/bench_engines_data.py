"""Shared corpus, embedding, and TSV/float32 dump preparation for 3-way engine benchmarks."""

from __future__ import annotations

import hashlib
import http.client
import json
import sqlite3
import struct
import time
from pathlib import Path
from typing import Any

import numpy as np

from bench.common import (
    CACHE_DIR,
    TODAY,
    escape_markdown_body,
    init_wiki_root,
    make_safe_doc_id,
    sanitize_bench_text,
    yaml_quote,
)
from bench.embed_server import LocalEmbedServer
from bench.run_beir import ensure_beir_dataset, load_beir_data

DIM = 384


def _esc_tsv(s: str) -> str:
    return s.replace("\\", "\\\\").replace("\t", "\\t").replace("\n", "\\n").replace("\r", " ")


def write_f32_bin(path: Path, mat: np.ndarray) -> None:
    """Write [rows, cols] float32 matrix with two little-endian int32 headers."""
    arr = np.ascontiguousarray(mat, dtype=np.float32)
    rows, cols = arr.shape
    with path.open("wb") as fh:
        fh.write(struct.pack("<ii", rows, cols))
        fh.write(arr.tobytes())


def write_tsv_docs(path: Path, docs: list[dict[str, str]]) -> None:
    with path.open("w", encoding="utf-8") as fh:
        for d in docs:
            fh.write(f"{d['kura_id']}\t{_esc_tsv(d['title'])}\t{_esc_tsv(d['text'])}\n")


def write_tsv_queries(path: Path, queries: list[tuple[str, str]]) -> None:
    with path.open("w", encoding="utf-8") as fh:
        for qid, qtext in queries:
            fh.write(f"{qid}\t{_esc_tsv(qtext)}\n")


def write_kura_wiki(root: Path, title: str, docs: list[dict[str, str]]) -> None:
    init_wiki_root(root, title=title)
    notes_dir = root / "notes"
    for d in docs:
        md = (
            "---\n"
            f"id: {d['kura_id']}\n"
            f"title: {yaml_quote(d['title'])}\n"
            "kind: note\n"
            "domain: notes\n"
            "status: active\n"
            "confidence: high\n"
            f"updated: {TODAY}\n"
            "tags: [bench]\n"
            "---\n\n"
            f"{d['body']}\n"
        )
        (notes_dir / f"{d['kura_id']}.md").write_text(md, encoding="utf-8")


def _normalize_rows(arr: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(arr, axis=1, keepdims=True)
    norms = np.where(norms > 1e-12, norms, 1.0)
    return (arr / norms).astype(np.float32)


def _embed_texts(texts: list[str], srv: LocalEmbedServer) -> np.ndarray:
    out: list[list[float]] = []
    batch = 64
    conn = http.client.HTTPConnection(srv.host, srv.port, timeout=120.0)
    try:
        for i in range(0, len(texts), batch):
            chunk = texts[i : i + batch]
            body = json.dumps({"texts": chunk}).encode("utf-8")
            conn.request("POST", "/embed", body=body, headers={"Content-Type": "application/json"})
            resp = conn.getresponse()
            raw = resp.read().decode("utf-8")
            if resp.status != 200:
                raise RuntimeError(f"embed server HTTP {resp.status}: {raw[:200]}")
            out.extend(json.loads(raw)["embeddings"])
    finally:
        conn.close()
    return _normalize_rows(np.asarray(out, dtype=np.float32))


def prepare_beir_workload(name: str, work_dir: Path) -> dict[str, Any]:
    """Prepare BEIR docs, queries, qrels, and real normalized 384-dim embeddings."""
    ds_dir = ensure_beir_dataset(name)
    corpus, queries_map, qrels_raw = load_beir_data(ds_dir)
    eval_qids = [qid for qid in sorted(qrels_raw.keys()) if qid in queries_map]

    docs: list[dict[str, str]] = []
    raw_to_kura: dict[str, str] = {}
    for idx, doc in enumerate(corpus):
        raw_id = doc["id"]
        kura_id = make_safe_doc_id(name, idx, raw_id)
        raw_to_kura[raw_id] = kura_id
        title = sanitize_bench_text(doc["title"] or raw_id).strip() or raw_id
        text = sanitize_bench_text(doc["text"])
        body = escape_markdown_body(text) or title
        docs.append({"kura_id": kura_id, "raw_id": raw_id, "title": title, "text": text, "body": body})

    queries: list[tuple[str, str]] = [(qid, sanitize_bench_text(queries_map[qid])) for qid in eval_qids]
    qrels: dict[str, dict[str, int]] = {}
    for qid in eval_qids:
        mapped: dict[str, int] = {}
        for cid, rel in qrels_raw[qid].items():
            if cid in raw_to_kura:
                mapped[raw_to_kura[cid]] = rel
        qrels[qid] = mapped

    wdir = work_dir / name
    wdir.mkdir(parents=True, exist_ok=True)
    dvec_path = wdir / "doc_vecs.bin"
    qvec_path = wdir / "query_vecs.bin"
    if not dvec_path.is_file() or not qvec_path.is_file():
        with LocalEmbedServer() as srv:
            doc_texts = [f"{d['title']}\n{d['text']}" if d["text"].strip() else d["title"] for d in docs]
            dvecs = _embed_texts(doc_texts, srv)
            qvecs = _embed_texts([q[1] for q in queries], srv)
            write_f32_bin(dvec_path, dvecs)
            write_f32_bin(qvec_path, qvecs)
            np.save(wdir / "doc_vecs.npy", dvecs)
            np.save(wdir / "query_vecs.npy", qvecs)
    else:
        dvecs = np.load(wdir / "doc_vecs.npy")
        qvecs = np.load(wdir / "query_vecs.npy")

    docs_tsv = wdir / "docs.tsv"
    q_tsv = wdir / "queries.tsv"
    write_tsv_docs(docs_tsv, docs)
    write_tsv_queries(q_tsv, queries)
    return {
        "name": name,
        "docs": docs,
        "queries": queries,
        "qrels": qrels,
        "doc_vecs": dvecs,
        "query_vecs": qvecs,
        "dir": wdir,
        "docs_tsv": docs_tsv,
        "queries_tsv": q_tsv,
        "doc_vecs_bin": dvec_path,
        "query_vecs_bin": qvec_path,
        "with_vecs": True,
    }


def _gen_scale_vocab() -> list[str]:
    topics = [
        "consensus", "raft", "paxos", "quorum", "wal", "checkpoint", "compaction",
        "btree", "lsm", "fts", "bm25", "inverted", "posting", "shard", "replica",
        "latency", "throughput", "simd", "avx2", "cache", "snapshot", "flock",
        "mutex", "epoll", "kqueue", "socket", "tls", "bearer", "hmac", "sha256",
        "markdown", "frontmatter", "wikilink", "memory", "recall", "abstain",
        "quantize", "vector", "cosine", "hnsw", "ivf", "hybrid", "rrf", "ranking",
        "token", "stemmer", "bigram", "cjk", "parser", "schema", "migration",
        "telemetry", "scheduler", "timer", "systemd", "backup", "restore", "audit",
    ]
    extra = [f"domain{i:03d}" for i in range(180)]
    return topics + extra


def prepare_scale_workload(n_docs: int, n_queries: int, work_dir: Path, seed: int = 42) -> dict[str, Any]:
    """Generate deterministic N-doc Markdown corpus + clustered 384-dim unit vectors."""
    wdir = work_dir / f"scale_{n_docs}"
    wdir.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(seed)
    vocab = _gen_scale_vocab()
    n_clusters = 64
    centers = _normalize_rows(rng.standard_normal((n_clusters, DIM)).astype(np.float32))

    dvec_path = wdir / "doc_vecs.bin"
    qvec_path = wdir / "query_vecs.bin"
    docs_tsv = wdir / "docs.tsv"
    q_tsv = wdir / "queries.tsv"
    docs: list[dict[str, str]] = []
    queries: list[tuple[str, str]] = []

    meta_path = wdir / "meta.json"
    if meta_path.is_file() and dvec_path.is_file() and qvec_path.is_file() and docs_tsv.is_file():
        dvecs = np.load(wdir / "doc_vecs.npy")
        qvecs = np.load(wdir / "query_vecs.npy")
        for line in docs_tsv.read_text(encoding="utf-8").splitlines():
            p = line.split("\t", 2)
            body = p[2].replace("\\n", "\n").replace("\\t", "\t").replace("\\\\", "\\")
            docs.append({"kura_id": p[0], "raw_id": p[0], "title": p[1], "text": body, "body": body})
        for line in q_tsv.read_text(encoding="utf-8").splitlines():
            p = line.split("\t", 1)
            queries.append((p[0], p[1]))
    else:
        cluster_ids = rng.integers(0, n_clusters, size=n_docs)
        noise = rng.standard_normal((n_docs, DIM)).astype(np.float32) * 0.25
        dvecs = _normalize_rows(centers[cluster_ids] + noise)
        q_cids = rng.integers(0, n_clusters, size=n_queries)
        q_noise = rng.standard_normal((n_queries, DIM)).astype(np.float32) * 0.15
        qvecs = _normalize_rows(centers[q_cids] + q_noise)

        for i in range(n_docs):
            cid = int(cluster_ids[i])
            t0 = vocab[cid % len(vocab)]
            t1 = vocab[(cid * 3 + 7) % len(vocab)]
            w_idx = rng.integers(0, len(vocab), size=14)
            words = [t0, t1, f"cluster{cid:02d}"] + [vocab[int(x)] for x in w_idx]
            did = f"doc-{i:05d}"
            title = f"{t0.capitalize()} {t1} record {i:05d}"
            body = f"Technical entry for {did} covering " + " ".join(words) + f". Marker ref{i % 500:03d}."
            docs.append({"kura_id": did, "raw_id": did, "title": title, "text": body, "body": body})

        for i in range(n_queries):
            cid = int(q_cids[i])
            t0 = vocab[cid % len(vocab)]
            t1 = vocab[(cid * 3 + 7) % len(vocab)]
            t2 = vocab[int(rng.integers(0, len(vocab)))]
            queries.append((f"q-{i:03d}", f"{t0} {t1} {t2} cluster{cid:02d}"))

        write_tsv_docs(docs_tsv, docs)
        write_tsv_queries(q_tsv, queries)
        write_f32_bin(dvec_path, dvecs)
        write_f32_bin(qvec_path, qvecs)
        np.save(wdir / "doc_vecs.npy", dvecs)
        np.save(wdir / "query_vecs.npy", qvecs)
        meta_path.write_text(json.dumps({"n_docs": n_docs, "n_queries": n_queries, "seed": seed}), encoding="utf-8")

    # Compute exact brute-force top-10 doc IDs for Recall@10 checking on vector search.
    gt_path = wdir / "vec_gt.json"
    if gt_path.is_file():
        vec_gt = json.loads(gt_path.read_text(encoding="utf-8"))
    else:
        sims = qvecs @ dvecs.T
        vec_gt = {}
        for i, (qid, _) in enumerate(queries):
            top_idx = np.argpartition(-sims[i], 10)[:10]
            top_idx = top_idx[np.argsort(-sims[i, top_idx])]
            vec_gt[qid] = [docs[int(j)]["kura_id"] for j in top_idx]
        gt_path.write_text(json.dumps(vec_gt), encoding="utf-8")

    return {
        "name": f"scale_{n_docs}",
        "docs": docs,
        "queries": queries,
        "qrels": {},
        "vec_gt": vec_gt,
        "doc_vecs": dvecs,
        "query_vecs": qvecs,
        "dir": wdir,
        "docs_tsv": docs_tsv,
        "queries_tsv": q_tsv,
        "doc_vecs_bin": dvec_path,
        "query_vecs_bin": qvec_path,
        "with_vecs": True,
    }


def write_kura_vectors_sqlite(wiki_root: Path, docs: list[dict[str, str]], dvecs: np.ndarray) -> None:
    """Populate .cache/kura-vectors.sqlite with identical L2-normalized i8 quantized vectors
    matching core/vector_store.blood's exact schema and SHA-256 content_sha contract.
    """
    cache_dir = wiki_root / ".cache"
    kdb = cache_dir / "kura.sqlite"
    vdb = cache_dir / "kura-vectors.sqlite"
    if vdb.exists():
        vdb.unlink()
    kconn = sqlite3.connect(str(kdb))
    rows = kconn.execute("SELECT doc_id, title, body_verified, body_unverified FROM docs").fetchall()
    kconn.close()
    sha_by_id: dict[str, str] = {}
    for did, title, bv, bu in rows:
        body = bv if (bv and bv.strip()) else bu
        text = f"{title}\n{body}" if (body and body.strip()) else title
        sha_by_id[did] = hashlib.sha256(text.encode("utf-8")).hexdigest()

    max_abs = np.maximum(np.max(np.abs(dvecs), axis=1, keepdims=True), 1e-12)
    q = np.clip(np.rint((dvecs / max_abs) * 127.0), -127, 127).astype(np.int8)
    dim = int(dvecs.shape[1])
    vconn = sqlite3.connect(str(vdb))
    vconn.execute("PRAGMA journal_mode=WAL")
    vconn.execute("CREATE TABLE IF NOT EXISTS vec_items (kind TEXT NOT NULL, item_id TEXT NOT NULL, content_sha TEXT NOT NULL, dim INTEGER NOT NULL, qvec BLOB NOT NULL, PRIMARY KEY(kind, item_id))")
    vconn.execute("CREATE TABLE IF NOT EXISTS vec_meta (key TEXT PRIMARY KEY, val TEXT NOT NULL)")
    space_key = "sha256:bench_shared_384"
    vconn.execute("INSERT OR REPLACE INTO vec_meta(key, val) VALUES ('space_key', ?)", (space_key,))
    vconn.execute("INSERT OR REPLACE INTO vec_meta(key, val) VALUES ('dim', ?)", (str(dim),))
    payload = [
        ("doc", d["kura_id"], sha_by_id[d["kura_id"]], dim, q[i].tobytes())
        for i, d in enumerate(docs)
        if d["kura_id"] in sha_by_id
    ]
    vconn.executemany(
        "INSERT OR REPLACE INTO vec_items(kind, item_id, content_sha, dim, qvec) VALUES (?, ?, ?, ?, ?)",
        payload,
    )
    vconn.commit()
    vconn.close()
