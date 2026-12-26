"""Per-engine runner sessions (kura, Apache Lucene 10.1, LanceDB) for 3-way interleaved benchmarks."""

from __future__ import annotations

import base64
import concurrent.futures
import http.client
import json
import os
import shutil
import subprocess
import time
import urllib.parse
from pathlib import Path
from typing import Any

import lancedb
import numpy as np
import pyarrow as pa

from bench.bench_engines_data import write_kura_vectors_sqlite, write_kura_wiki
from bench.common import CACHE_DIR, REPO_ROOT, KuraServer, run_kura_cli

JDK_BIN = CACHE_DIR / "jdk21" / "bin"
LUCENE_JARS = CACHE_DIR / "lucene"
LUCENE_SRC = REPO_ROOT / "bench" / "lucene_runner" / "LuceneBenchServer.java"
LUCENE_CLS = CACHE_DIR / "lucene_cls"


def proc_kb(pid: int, key: str) -> int:
    try:
        for line in Path(f"/proc/{pid}/status").read_text(encoding="utf-8").splitlines():
            if line.startswith(key):
                return int(line.split()[1])
    except OSError:
        pass
    return 0


def pct(vals: list[float], p: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    idx = (p / 100.0) * (len(s) - 1)
    lo = int(idx)
    hi = min(len(s) - 1, lo + 1)
    w = idx - lo
    return s[lo] * (1.0 - w) + s[hi] * w


def rrf_merge(a: list[str], b: list[str], top: int) -> list[str]:
    scores: dict[str, float] = {}
    for i, did in enumerate(a):
        scores[did] = scores.get(did, 0.0) + 1.0 / (60.0 + i + 1)
    for i, did in enumerate(b):
        scores[did] = scores.get(did, 0.0) + 1.0 / (60.0 + i + 1)
    return [k for k, _ in sorted(scores.items(), key=lambda x: (-x[1], x[0]))[:top]]


def compile_lucene() -> str:
    LUCENE_CLS.mkdir(parents=True, exist_ok=True)
    cp = ":".join(str(j) for j in sorted(LUCENE_JARS.glob("*.jar")))
    cls_file = LUCENE_CLS / "LuceneBenchServer.class"
    if not cls_file.is_file() or cls_file.stat().st_mtime < LUCENE_SRC.stat().st_mtime:
        subprocess.run([str(JDK_BIN / "javac"), "-cp", cp, "-d", str(LUCENE_CLS), str(LUCENE_SRC)], check=True)
    return f"{LUCENE_CLS}:{cp}"


def _kura_http_req(conn: http.client.HTTPConnection, method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
    headers = {"Content-Type": "application/json", "Accept": "application/json"} if body is not None else {}
    data = json.dumps(body).encode("utf-8") if body is not None else None
    conn.request(method, path, body=data, headers=headers)
    resp = conn.getresponse()
    raw = resp.read().decode("utf-8")
    if resp.status != 200:
        raise RuntimeError(f"kura HTTP {resp.status}: {raw[:200]}")
    return json.loads(raw)


def _vec_b64(vec: np.ndarray) -> str:
    return base64.b64encode(np.ascontiguousarray(vec, dtype="<f4").tobytes()).decode("ascii")


class KuraDirectBenchSession:
    """In-process engine benchmark session (1-to-1 protocol twin of LuceneBenchSession)."""

    name = "kura"

    def __init__(self, wl: dict[str, Any], kura_bin: Path, wiki_dir: Path, top: int) -> None:
        self.wl, self.kura_bin, self.wiki_dir, self.top = wl, kura_bin, wiki_dir, top
        self.build_ms = 0.0
        self.proc: subprocess.Popen[str] | None = None
        self._warmed: set[str] = set()

    def _cmd(self, line: str) -> dict[str, Any]:
        assert self.proc is not None and self.proc.stdin is not None and self.proc.stdout is not None
        self.proc.stdin.write(line + "\n")
        self.proc.stdin.flush()
        raw = self.proc.stdout.readline()
        if not raw:
            raise RuntimeError(f"kura bench-engine died: {self.proc.stderr.read() if self.proc.stderr else ''}")
        res = json.loads(raw)
        if not res.get("ok"):
            raise RuntimeError(f"kura bench-engine error: {res}")
        return res

    def open(self) -> None:
        if self.wiki_dir.exists():
            shutil.rmtree(self.wiki_dir)
        write_kura_wiki(self.wiki_dir, self.wl["name"], self.wl["docs"])
        t0 = time.perf_counter()
        run_kura_cli(self.kura_bin, ["sync-index", "--root", str(self.wiki_dir), "--rebuild", "--json"], timeout=180)
        self.build_ms = (time.perf_counter() - t0) * 1000.0
        write_kura_vectors_sqlite(self.wiki_dir, self.wl["docs"], self.wl["doc_vecs"])
        self.proc = subprocess.Popen(
            [str(self.kura_bin), "bench-engine"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
        )
        self._cmd(f"open\t{self.wiki_dir}\t{self.wl['queries_tsv']}\t{self.wl['query_vecs_bin']}")

    def modes(self) -> list[str]:
        return ["lex", "vec", "hybrid"]

    def run_round(self, mode: str, keep_hits: bool) -> dict[str, Any]:
        warm = 60 if mode not in self._warmed else 15
        self._warmed.add(mode)
        r = self._cmd(f"bench\t{mode}\t{self.top}\t{warm}\t1\t{'true' if keep_hits else 'false'}")
        return {
            "p50_ms": r["p50_ms"], "p95_ms": r["p95_ms"], "p99_ms": r["p99_ms"],
            "wall_ms": r["wall_ms"], "qps": r["qps"], "errors": 0, "hits": r["hits"],
            "rss_mb": r["rss_kb"] / 1024.0, "hwm_mb": r["hwm_kb"] / 1024.0,
        }

    def run_concurrent(self, mode: str) -> float:
        return float(self._cmd(f"concurrent\t{mode}\t{self.top}\t8\t512")["qps"])

    def run_updates(self) -> float:
        lats = [float(self._cmd(f"update\t{self.wl['docs'][k]['kura_id']}\tUpdated\tupdtok{k}")["update_ms"]) for k in range(5)]
        return round(pct(lats, 50), 3)

    def mem_mb(self) -> tuple[float, float]:
        st = self._cmd("stats")
        return (round(st["rss_kb"] / 1024.0, 2), round(st["hwm_kb"] / 1024.0, 2))

    def close(self) -> None:
        if self.proc:
            try:
                if self.proc.stdin:
                    self.proc.stdin.write("quit\n")
                    self.proc.stdin.flush()
            except OSError:
                pass
            self.proc.wait(timeout=10)


class KuraHttpBenchSession:
    name = "kura-http"

    def __init__(self, wl: dict[str, Any], kura_bin: Path, wiki_dir: Path, top: int) -> None:
        self.wl = wl
        self.top = top
        self.kura_bin = kura_bin
        self.wiki_dir = wiki_dir
        self.build_ms = 0.0
        self.has_post = False
        self.srv: KuraServer | None = None
        self.conn: http.client.HTTPConnection | None = None
        self._qvec_b64: list[str] = [_vec_b64(v) for v in wl["query_vecs"]]

    def open(self) -> None:
        if self.wiki_dir.exists():
            shutil.rmtree(self.wiki_dir)
        write_kura_wiki(self.wiki_dir, self.wl["name"], self.wl["docs"])
        t0 = time.perf_counter()
        run_kura_cli(self.kura_bin, ["sync-index", "--root", str(self.wiki_dir), "--rebuild", "--json"], timeout=180)
        self.build_ms = (time.perf_counter() - t0) * 1000.0
        write_kura_vectors_sqlite(self.wiki_dir, self.wl["docs"], self.wl["doc_vecs"])
        self.srv = KuraServer(self.kura_bin, self.wiki_dir, timeout=60.0)
        self.srv.__enter__()
        self.conn = http.client.HTTPConnection(self.srv.host, self.srv.port, timeout=30)
        try:
            self.conn.request("POST", "/api/search", body=b'{"query":"test","top":1,"min_score":0.0}', headers={"Content-Type": "application/json"})
            r = self.conn.getresponse()
            r.read()
            self.has_post = r.status == 200
        except Exception:
            self.has_post = False
        for i in range(min(30, len(self.wl["queries"]))):
            qp = urllib.parse.urlencode({"q": self.wl["queries"][i][1], "top": self.top, "min_score": "0.0"})
            _kura_http_req(self.conn, "GET", f"/api/search?{qp}")
            if self.has_post:
                _kura_http_req(self.conn, "POST", "/api/search", {"query": "", "query_vec_f32_b64": self._qvec_b64[i], "top": self.top, "min_score": 0.0})

    def modes(self) -> list[str]:
        return ["lex", "vec", "hybrid"] if self.has_post else ["lex"]

    def run_round(self, mode: str, keep_hits: bool) -> dict[str, Any]:
        assert self.conn is not None and self.srv is not None and self.srv.proc is not None
        queries = self.wl["queries"]
        lats: list[float] = []
        hits_all: list[list[str]] = []
        errs = 0
        tw0 = time.perf_counter()
        for i, (_, qtxt) in enumerate(queries):
            t1 = time.perf_counter()
            try:
                if mode == "lex":
                    qp = urllib.parse.urlencode({"q": qtxt, "top": self.top, "min_score": "0.0"})
                    data = _kura_http_req(self.conn, "GET", f"/api/search?{qp}")
                elif mode == "vec":
                    data = _kura_http_req(self.conn, "POST", "/api/search", {"query": "", "query_vec_f32_b64": self._qvec_b64[i], "top": self.top, "min_score": 0.0})
                else:
                    data = _kura_http_req(self.conn, "POST", "/api/search", {"query": qtxt, "query_vec_f32_b64": self._qvec_b64[i], "top": self.top, "min_score": 0.0})
                ids = [h["id"] for h in data.get("results", [])]
            except Exception:
                errs += 1
                ids = []
            lats.append((time.perf_counter() - t1) * 1000.0)
            if keep_hits:
                hits_all.append(ids)
        wall_ms = (time.perf_counter() - tw0) * 1000.0
        pid = self.srv.proc.pid
        return {
            "p50_ms": pct(lats, 50), "p95_ms": pct(lats, 95), "p99_ms": pct(lats, 99),
            "wall_ms": wall_ms, "qps": len(queries) / max(1e-6, wall_ms / 1000.0),
            "errors": errs, "hits": hits_all,
            "rss_mb": proc_kb(pid, "VmRSS:") / 1024.0, "hwm_mb": proc_kb(pid, "VmHWM:") / 1024.0,
        }

    def run_concurrent(self, mode: str) -> float:
        assert self.srv is not None
        queries, b64s = self.wl["queries"], self._qvec_b64
        host, port, top = self.srv.host, self.srv.port, self.top

        def _worker(wi: int) -> int:
            wc = http.client.HTTPConnection(host, port, timeout=30)
            try:
                for k in range(64):
                    qi = (wi * 31 + k) % len(queries)
                    if mode == "lex":
                        qp = urllib.parse.urlencode({"q": queries[qi][1], "top": top, "min_score": "0.0"})
                        _kura_http_req(wc, "GET", f"/api/search?{qp}")
                    else:
                        _kura_http_req(wc, "POST", "/api/search", {"query": "", "query_vec_f32_b64": b64s[qi], "top": top, "min_score": 0.0})
                return 64
            finally:
                wc.close()

        tc0 = time.perf_counter()
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
            done = sum(ex.map(_worker, range(8)))
        return round(done / max(1e-6, time.perf_counter() - tc0), 2)

    def run_updates(self) -> float:
        assert self.conn is not None
        lats: list[float] = []
        for k in range(5):
            did = self.wl["docs"][k]["kura_id"]
            pg = _kura_http_req(self.conn, "GET", f"/api/page?target={urllib.parse.quote(did)}")
            md = f"---\nid: {did}\ntitle: Updated {did}\nkind: note\ndomain: notes\nstatus: active\nconfidence: high\nupdated: 2026-12-26\ntags: [bench]\n---\n\nUpdated body marker updtok{k}.\n"
            t0 = time.perf_counter()
            _kura_http_req(self.conn, "POST", "/api/write", {"path": f"notes/{did}.md", "content": md, "expected_sha256": pg["sha256"], "sync_index": True})
            lats.append((time.perf_counter() - t0) * 1000.0)
        return round(pct(lats, 50), 3)

    def mem_mb(self) -> tuple[float, float]:
        pid = self.srv.proc.pid if (self.srv and self.srv.proc) else 0
        return (round(proc_kb(pid, "VmRSS:") / 1024.0, 2), round(proc_kb(pid, "VmHWM:") / 1024.0, 2))

    def close(self) -> None:
        if self.conn:
            self.conn.close()
        if self.srv:
            self.srv.__exit__(None, None, None)


class LuceneBenchSession:
    name = "lucene"

    def __init__(self, wl: dict[str, Any], idx_dir: Path, cp: str, top: int) -> None:
        self.wl, self.idx_dir, self.cp, self.top = wl, idx_dir, cp, top
        self.build_ms = 0.0
        self.proc: subprocess.Popen[str] | None = None
        self._warmed: set[str] = set()

    def _cmd(self, line: str) -> dict[str, Any]:
        assert self.proc is not None and self.proc.stdin is not None and self.proc.stdout is not None
        self.proc.stdin.write(line + "\n")
        self.proc.stdin.flush()
        raw = self.proc.stdout.readline()
        if not raw:
            raise RuntimeError(f"Lucene died: {self.proc.stderr.read() if self.proc.stderr else ''}")
        res = json.loads(raw)
        if not res.get("ok"):
            raise RuntimeError(f"Lucene error: {res}")
        return res

    def open(self) -> None:
        self.proc = subprocess.Popen(
            [str(JDK_BIN / "java"), "--add-modules", "jdk.incubator.vector", "-Xms128m", "-Xmx2g", "-cp", self.cp, "LuceneBenchServer"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
        )
        bld = self._cmd(
            f"build\t{self.idx_dir}\t{self.wl['docs_tsv']}\t{self.wl['doc_vecs_bin']}\t"
            f"{self.wl['queries_tsv']}\t{self.wl['query_vecs_bin']}\ttrue"
        )
        self.build_ms = float(bld["build_ms"])

    def modes(self) -> list[str]:
        return ["lex", "vec", "hybrid"]

    def run_round(self, mode: str, keep_hits: bool) -> dict[str, Any]:
        warm = 300 if mode not in self._warmed else 20
        self._warmed.add(mode)
        r = self._cmd(f"bench\t{mode}\t{self.top}\t{warm}\t1\t{'true' if keep_hits else 'false'}")
        return {
            "p50_ms": r["p50_ms"], "p95_ms": r["p95_ms"], "p99_ms": r["p99_ms"],
            "wall_ms": r["wall_ms"], "qps": r["qps"], "errors": 0, "hits": r["hits"],
            "rss_mb": r["rss_kb"] / 1024.0, "hwm_mb": r["hwm_kb"] / 1024.0,
        }

    def run_concurrent(self, mode: str) -> float:
        return float(self._cmd(f"concurrent\t{mode}\t{self.top}\t8\t512")["qps"])

    def run_updates(self) -> float:
        lats = [float(self._cmd(f"update\t{self.wl['docs'][k]['kura_id']}\tUpdated\tupdtok{k}\t{k}")["update_ms"]) for k in range(5)]
        return round(pct(lats, 50), 3)

    def mem_mb(self) -> tuple[float, float]:
        st = self._cmd("stats")
        return (round(st["rss_kb"] / 1024.0, 2), round(st["hwm_kb"] / 1024.0, 2))

    def close(self) -> None:
        if self.proc:
            try:
                if self.proc.stdin:
                    self.proc.stdin.write("quit\n")
                    self.proc.stdin.flush()
            except OSError:
                pass
            self.proc.wait(timeout=10)


class LanceBenchSession:
    name = "lancedb"

    def __init__(self, wl: dict[str, Any], db_dir: Path, top: int, use_ivf: bool) -> None:
        self.wl, self.db_dir, self.top, self.use_ivf = wl, db_dir, top, use_ivf
        self.build_ms = 0.0
        self.tbl: Any = None

    def open(self) -> None:
        if self.db_dir.exists():
            shutil.rmtree(self.db_dir)
        docs, dvecs, queries, qvecs = self.wl["docs"], self.wl["doc_vecs"], self.wl["queries"], self.wl["query_vecs"]
        dim = int(dvecs.shape[1])
        t0 = time.perf_counter()
        db = lancedb.connect(str(self.db_dir))
        table = pa.table({
            "doc_id": [d["kura_id"] for d in docs],
            "text": [f"{d['title']}\n{d['text']}" for d in docs],
            "vec": pa.FixedSizeListArray.from_arrays(pa.array(dvecs.reshape(-1), type=pa.float32()), dim),
        })
        self.tbl = db.create_table("docs", table, mode="overwrite")
        self.tbl.create_fts_index("text", replace=True, use_tantivy=False)
        if self.use_ivf and len(docs) >= 2000:
            nparts = min(256, max(16, int(np.sqrt(len(docs)))))
            self.tbl.create_index(metric="cosine", vector_column_name="vec", num_partitions=nparts, num_sub_vectors=32, replace=True)
        self.build_ms = (time.perf_counter() - t0) * 1000.0
        for i in range(min(30, len(queries))):
            self.tbl.search(queries[i][1], query_type="fts").select(["doc_id", "_score"]).limit(self.top).to_list()
            self.tbl.search(qvecs[i], query_type="vector").select(["doc_id", "_distance"]).nprobes(24).limit(self.top).to_list()

    def modes(self) -> list[str]:
        return ["lex", "vec", "hybrid"]

    def run_round(self, mode: str, keep_hits: bool) -> dict[str, Any]:
        queries, qvecs = self.wl["queries"], self.wl["query_vecs"]
        use_ivf = self.use_ivf and len(self.wl["docs"]) >= 2000
        lats: list[float] = []
        hits_all: list[list[str]] = []
        errs = 0
        tw0 = time.perf_counter()
        for i, (_, qtxt) in enumerate(queries):
            t1 = time.perf_counter()
            try:
                if mode == "lex":
                    ids = [x["doc_id"] for x in self.tbl.search(qtxt, query_type="fts").select(["doc_id", "_score"]).limit(self.top).to_list()]
                elif mode == "vec":
                    qb = self.tbl.search(qvecs[i], query_type="vector").select(["doc_id", "_distance"]).limit(self.top)
                    if use_ivf:
                        qb = qb.nprobes(24)
                    ids = [x["doc_id"] for x in qb.to_list()]
                else:
                    cand = max(self.top * 10, 64)
                    lr = self.tbl.search(qtxt, query_type="fts").select(["doc_id", "_score"]).limit(cand).to_list()
                    vb = self.tbl.search(qvecs[i], query_type="vector").select(["doc_id", "_distance"]).limit(cand)
                    if use_ivf:
                        vb = vb.nprobes(24)
                    vr = vb.to_list()
                    ids = rrf_merge([x["doc_id"] for x in lr], [x["doc_id"] for x in vr], self.top)
            except Exception:
                errs += 1
                ids = []
            lats.append((time.perf_counter() - t1) * 1000.0)
            if keep_hits:
                hits_all.append(ids)
        wall_ms = (time.perf_counter() - tw0) * 1000.0
        return {
            "p50_ms": pct(lats, 50), "p95_ms": pct(lats, 95), "p99_ms": pct(lats, 99),
            "wall_ms": wall_ms, "qps": len(queries) / max(1e-6, wall_ms / 1000.0),
            "errors": errs, "hits": hits_all,
            "rss_mb": proc_kb(os.getpid(), "VmRSS:") / 1024.0, "hwm_mb": proc_kb(os.getpid(), "VmHWM:") / 1024.0,
        }

    def run_concurrent(self, mode: str) -> float:
        queries, qvecs = self.wl["queries"], self.wl["query_vecs"]
        use_ivf = self.use_ivf and len(self.wl["docs"]) >= 2000

        def _worker(wi: int) -> int:
            for k in range(64):
                qi = (wi * 31 + k) % len(queries)
                if mode == "lex":
                    self.tbl.search(queries[qi][1], query_type="fts").select(["doc_id", "_score"]).limit(self.top).to_list()
                else:
                    vb = self.tbl.search(qvecs[qi], query_type="vector").select(["doc_id", "_distance"]).limit(self.top)
                    if use_ivf:
                        vb = vb.nprobes(24)
                    vb.to_list()
            return 64

        tc0 = time.perf_counter()
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
            done = sum(ex.map(_worker, range(8)))
        return round(done / max(1e-6, time.perf_counter() - tc0), 2)

    def run_updates(self) -> float:
        lats: list[float] = []
        for k in range(5):
            did = self.wl["docs"][k]["kura_id"]
            t0 = time.perf_counter()
            self.tbl.delete(f"doc_id = '{did}'")
            self.tbl.add([{"doc_id": did, "text": f"Updated {did} token updtok{k}", "vec": self.wl["query_vecs"][k].tolist()}])
            lats.append((time.perf_counter() - t0) * 1000.0)
        return round(pct(lats, 50), 3)

    def mem_mb(self) -> tuple[float, float]:
        return (round(proc_kb(os.getpid(), "VmRSS:") / 1024.0, 2), round(proc_kb(os.getpid(), "VmHWM:") / 1024.0, 2))

    def close(self) -> None:
        self.tbl = None
