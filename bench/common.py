"""Shared dataset caching, kura CLI/HTTP drivers, formatting, and IR metrics."""

from __future__ import annotations

import hashlib
import http.client
import json
import math
import os
import re
import shutil
import statistics
import subprocess
import time
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
CACHE_DIR = REPO_ROOT / ".cache" / "bench"
TODAY = "2026-12-25"


def resolve_kura_bin(explicit: str | None = None) -> Path:
    """Resolve the kura binary: explicit path, KURA_BIN env, ~/.local/bin/kura, or ./kura."""
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit))
    env_bin = os.environ.get("KURA_BIN", "").strip()
    if env_bin:
        candidates.append(Path(env_bin))
    candidates.append(Path.home() / ".local" / "bin" / "kura")
    candidates.append(REPO_ROOT / "kura")
    for cand in candidates:
        if cand.is_file() and os.access(cand, os.X_OK):
            return cand.resolve()
    raise FileNotFoundError(f"kura binary not found or not executable in {candidates}")


def run_kura_cli(
    bin_path: Path,
    args: list[str],
    *,
    timeout: float = 120.0,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    """Run kura CLI subprocess and optionally raise on non-zero exit."""
    env = os.environ.copy()
    env.setdefault("KURA_NO_TELEMETRY", "1")
    proc = subprocess.run(
        [str(bin_path), *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
        env=env,
    )
    if check and proc.returncode != 0:
        raise RuntimeError(
            f"kura {' '.join(args[:4])} failed (rc={proc.returncode}): "
            f"stdout={proc.stdout[:400]!r} stderr={proc.stderr[:400]!r}"
        )
    return proc


def ensure_downloaded(url: str, dest: Path, *, min_bytes: int = 1024, timeout: float = 120.0) -> Path:
    """Download URL atomically into dest if absent or below min_bytes."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.is_file() and dest.stat().st_size >= min_bytes:
        return dest
    tmp = dest.with_suffix(dest.suffix + ".part")
    req = urllib.request.Request(url, headers={"User-Agent": "kura-bench/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp, tmp.open("wb") as fh:
        shutil.copyfileobj(resp, fh, length=1024 * 256)
    if tmp.stat().st_size < min_bytes:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"downloaded file too small ({dest}): < {min_bytes} bytes")
    tmp.replace(dest)
    return dest


def extract_zip(zip_path: Path, out_dir: Path, required_files: list[str]) -> Path:
    """Extract zip_path into out_dir if required_files are not already present."""
    if all((out_dir / rel).is_file() and (out_dir / rel).stat().st_size > 0 for rel in required_files):
        return out_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path, "r") as zf:
        zf.extractall(out_dir.parent)
    for rel in required_files:
        fp = out_dir / rel
        if not fp.is_file() or fp.stat().st_size == 0:
            raise FileNotFoundError(f"missing expected extracted file: {fp}")
    return out_dir


class KuraServer:
    """Persistent `kura serve --host 127.0.0.1 --port 0` client with HTTP/1.1 keep-alive."""

    def __init__(
        self,
        bin_path: Path,
        root: Path,
        *,
        timeout: float = 30.0,
        extra_env: dict[str, str] | None = None,
    ) -> None:
        self.bin_path = bin_path
        self.root = root
        self.timeout = timeout
        self.extra_env = dict(extra_env or {})
        self.proc: subprocess.Popen[str] | None = None
        self.host = "127.0.0.1"
        self.port = 0
        self._conn: http.client.HTTPConnection | None = None

    def __enter__(self) -> KuraServer:
        env = {**os.environ, **self.extra_env}
        env.setdefault("KURA_NO_TELEMETRY", "1")
        self.proc = subprocess.Popen(
            [str(self.bin_path), "serve", "--root", str(self.root), "--host", "127.0.0.1", "--port", "0"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            env=env,
        )
        assert self.proc.stderr is not None
        line = self.proc.stderr.readline()
        m = re.search(r"http://([^:\s]+):(\d+)/mcp", line)
        if not m:
            rest = self.proc.stderr.read()
            self.proc.kill()
            raise RuntimeError(f"failed to parse kura serve URL from stderr: {line!r} {rest!r}")
        self.host = m.group(1)
        self.port = int(m.group(2))
        self._conn = http.client.HTTPConnection(self.host, self.port, timeout=self.timeout)
        return self

    def __exit__(self, *_exc: object) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception:
                pass
            self._conn = None
        if self.proc is not None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5.0)
            self.proc = None

    def _reconnect(self) -> http.client.HTTPConnection:
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception:
                pass
        self._conn = http.client.HTTPConnection(self.host, self.port, timeout=self.timeout)
        return self._conn

    def request_json(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
    ) -> tuple[int, dict[str, Any]]:
        """Send an HTTP JSON request over the persistent connection with reconnect retry."""
        body = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {"Content-Type": "application/json"} if payload is not None else {}
        for attempt in range(2):
            conn = self._conn or self._reconnect()
            try:
                conn.request(method, path, body=body, headers=headers)
                resp = conn.getresponse()
                raw = resp.read().decode("utf-8")
                if resp.getheader("Connection", "").lower() == "close":
                    self._reconnect()
                return resp.status, json.loads(raw)
            except (http.client.HTTPException, OSError):
                if attempt == 1:
                    raise
                self._reconnect()
        raise RuntimeError("unreachable")

    def search(
        self,
        query: str,
        *,
        top: int = 10,
        min_score: float = 0.0,
        domain: str = "",
        active_only: bool = False,
    ) -> dict[str, Any]:
        params: dict[str, str] = {"q": query, "top": str(top), "min_score": str(min_score)}
        if domain:
            params["domain"] = domain
        if active_only:
            params["active_only"] = "true"
        qs = urllib.parse.urlencode(params)
        status, data = self.request_json("GET", f"/api/search?{qs}")
        if status != 200:
            raise RuntimeError(f"GET /api/search failed ({status}): {data}")
        return data

    def memory_search(
        self,
        query: str,
        *,
        project: str = "",
        agent: str = "",
        kind: str = "",
        top: int = 8,
        min_score: float = 0.5,
        all_scopes: bool = False,
        include_candidates: bool = False,
        include_archived: bool = False,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "query": query,
            "top": top,
            "min_score": min_score,
            "all_scopes": all_scopes,
            "include_candidates": include_candidates,
            "include_archived": include_archived,
        }
        if project:
            payload["project"] = project
        if agent:
            payload["agent"] = agent
        if kind:
            payload["kind"] = kind
        status, data = self.request_json("POST", "/api/memory/search", payload)
        if status != 200:
            raise RuntimeError(f"POST /api/memory/search failed ({status}): {data}")
        return data

    def recall(
        self,
        query: str,
        *,
        project: str = "",
        agent: str = "",
        budget_bytes: int = 8192,
        top_memories: int = 6,
        top_wiki: int = 4,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "query": query,
            "budget_bytes": budget_bytes,
            "top_memories": top_memories,
            "top_wiki": top_wiki,
        }
        if project:
            payload["project"] = project
        if agent:
            payload["agent"] = agent
        status, data = self.request_json("POST", "/api/recall", payload)
        if status != 200:
            raise RuntimeError(f"POST /api/recall failed ({status}): {data}")
        return data

    def memory_save(self, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        return self.request_json("POST", "/api/memory/save", payload)

    def memory_forget(self, mem_id: str, expected_sha256: str = "") -> tuple[int, dict[str, Any]]:
        payload: dict[str, Any] = {"id": mem_id}
        if expected_sha256:
            payload["expected_sha256"] = expected_sha256
        return self.request_json("POST", "/api/memory/forget", payload)

    def embed_sync(self, kind: str = "all") -> dict[str, Any]:
        status, data = self.request_json("POST", "/api/embed/sync", {"kind": kind})
        if status != 200:
            raise RuntimeError(f"POST /api/embed/sync failed ({status}): {data}")
        return data


def yaml_quote(s: str) -> str:
    """Double-quote a scalar safely for kura's frontmatter parser."""
    cleaned = s.replace("\\", "\\\\").replace('"', '\\"').replace("\r", " ").replace("\n", " ")
    return f'"{cleaned}"'


def escape_markdown_body(text: str) -> str:
    """Prevent body lines equal to '---' from breaking frontmatter scanning."""
    out: list[str] = []
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if line.strip() == "---":
            out.append("- --")
        else:
            out.append(line)
    return "\n".join(out).strip()


def sanitize_bench_text(text: str) -> str:
    """Neutralize accidental credential-like prefixes in public text if any exist."""
    cleaned = text.replace("\x00", " ").strip()
    # Avoid tripping kura's secret scanner on public code/API snippets.
    for pat, repl in (
        (r"(gh[pousr]_)([A-Za-z0-9]{20,})", r"\1<redacted>"),
        (r"(github_pat_)([A-Za-z0-9_]{30,})", r"\1<redacted>"),
        (r"(sk-(?:proj|svcacct|ant)-[A-Za-z0-9_-]{20,})", r"sk-redacted"),
        (r"(AIza[A-Za-z0-9_-]{35,})", r"AIza-redacted"),
        (r"((?:AKIA|ASIA)[A-Za-z0-9]{16,})", r"AKIA-redacted"),
        (r"(xox[bpao]-[A-Za-z0-9-]{10,})", r"xox-redacted"),
        (r"(-----BEGIN [A-Z0-9 ]*PRIVATE KEY)", r"-----REDACTED PRIVATE KEY"),
    ):
        cleaned = re.sub(pat, repl, cleaned)
    return cleaned


def chunk_text_utf8(text: str, max_bytes: int = 750) -> list[str]:
    """Split text into UTF-8 chunks strictly <= max_bytes on sentence/word boundaries."""
    s = sanitize_bench_text(text)
    if not s:
        return []
    if len(s.encode("utf-8")) <= max_bytes:
        return [s]
    chunks: list[str] = []
    cur = ""
    # Split by lines/sentences first, then words, then byte-safe slice.
    units = re.split(r"(?<=[.!?\n])\s+", s)
    for unit in units:
        unit = unit.strip()
        if not unit:
            continue
        cand = f"{cur} {unit}".strip() if cur else unit
        if len(cand.encode("utf-8")) <= max_bytes:
            cur = cand
            continue
        if cur:
            chunks.append(cur)
            cur = ""
        if len(unit.encode("utf-8")) <= max_bytes:
            cur = unit
            continue
        for word in unit.split():
            wcand = f"{cur} {word}".strip() if cur else word
            if len(wcand.encode("utf-8")) <= max_bytes:
                cur = wcand
                continue
            if cur:
                chunks.append(cur)
                cur = ""
            if len(word.encode("utf-8")) <= max_bytes:
                cur = word
            else:
                raw = word.encode("utf-8")
                pos = 0
                while pos < len(raw):
                    end = min(pos + max_bytes, len(raw))
                    while end > pos and (raw[end - 1] & 0xC0) == 0x80:
                        end -= 1
                    if end == pos:
                        end = min(pos + max_bytes, len(raw))
                    part = raw[pos:end].decode("utf-8", errors="ignore").strip()
                    if part:
                        chunks.append(part)
                    pos = end
    if cur:
        chunks.append(cur)
    return [c for c in chunks if c and len(c.encode("utf-8")) <= max_bytes]


def make_safe_doc_id(prefix: str, idx: int, raw_id: str) -> str:
    """Create a deterministic lowercase kebab-case filename stem and doc_id."""
    digest = hashlib.sha1(raw_id.encode("utf-8")).hexdigest()[:8]
    return f"{prefix}-{idx:06d}-{digest}"


def init_wiki_root(root: Path, title: str = "Benchmark Corpus") -> None:
    """Create minimal valid wiki scaffold without invoking an extra subprocess."""
    for dname in ("notes", "inbox", "sources", "memories"):
        (root / dname).mkdir(parents=True, exist_ok=True)
    (root / "index.md").write_text(
        f"---\nid: index\ntitle: {yaml_quote(title)}\nkind: index\ndomain: root\nupdated: {TODAY}\n---\n\n# {title}\n\n<!-- kura:generated-index -->\n",
        encoding="utf-8",
    )
    (root / "log.md").write_text(
        f"# Wiki operation log\n\n## [{TODAY}] ingest | benchmark init\n\n- Initialized isolated benchmark root.\n",
        encoding="utf-8",
    )
    (root / "README.md").write_text(f"# {title}\n", encoding="utf-8")
    (root / "AGENTS.md").write_text("# Benchmark Root\n", encoding="utf-8")


def ndcg_at_k(qrels: dict[str, int], ranked_ids: list[str], k: int = 10) -> float:
    """Compute BEIR/trec_eval nDCG@k with linear gain (rel / log2(rank + 1))."""
    if not qrels:
        return 0.0
    dcg = 0.0
    for rank, doc_id in enumerate(ranked_ids[:k], start=1):
        rel = qrels.get(doc_id, 0)
        if rel > 0:
            dcg += float(rel) / math.log2(rank + 1)
    ideal_rels = sorted((r for r in qrels.values() if r > 0), reverse=True)[:k]
    idcg = sum(float(r) / math.log2(rank + 1) for rank, r in enumerate(ideal_rels, start=1))
    return dcg / idcg if idcg > 0.0 else 0.0


def recall_at_k(relevant_ids: set[str], ranked_ids: list[str], k: int) -> float:
    """Compute standard Recall@k = |relevant & top_k| / |relevant|."""
    if not relevant_ids:
        return 0.0
    hits = sum(1 for doc_id in ranked_ids[:k] if doc_id in relevant_ids)
    return hits / len(relevant_ids)


def mrr_at_k(relevant_ids: set[str], ranked_ids: list[str], k: int = 10) -> float:
    """Compute MRR@k = 1 / rank_of_first_relevant."""
    for rank, doc_id in enumerate(ranked_ids[:k], start=1):
        if doc_id in relevant_ids:
            return 1.0 / rank
    return 0.0


def latency_stats(latencies_ms: list[float]) -> dict[str, float]:
    """Compute summary latency statistics in milliseconds."""
    if not latencies_ms:
        return {"n": 0, "min_ms": 0.0, "p50_ms": 0.0, "p95_ms": 0.0, "mean_ms": 0.0}
    ordered = sorted(latencies_ms)
    n = len(ordered)
    p95_idx = min(n - 1, int(0.95 * (n - 1)))
    return {
        "n": n,
        "min_ms": round(ordered[0], 3),
        "p50_ms": round(statistics.median(ordered), 3),
        "p95_ms": round(ordered[p95_idx], 3),
        "mean_ms": round(statistics.fmean(ordered), 3),
    }


def write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    """Write JSON report atomically."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)
