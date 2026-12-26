"""Local ONNX all-MiniLM-L6-v2 embedding HTTP server with persistent SHA-256 cache."""

from __future__ import annotations

import argparse
import glob
import hashlib
import http.client
import json
import os
import queue
import re
import sqlite3
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_VENV_PYTHON = REPO_ROOT / ".cache" / "embed_venv" / "bin" / "python"
DEFAULT_CACHE_DB = REPO_ROOT / ".cache" / "bench" / "embed_cache.sqlite"
DEFAULT_MODEL_GLOB = str(
    Path.home()
    / ".cache"
    / "huggingface"
    / "hub"
    / "models--sentence-transformers--all-MiniLM-L6-v2"
    / "snapshots"
    / "*"
)
EMBED_DIM = 384


def resolve_embed_python(explicit: str | None = None) -> Path:
    """Resolve Python interpreter containing onnxruntime, tokenizers, and numpy."""
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit))
    env_py = os.environ.get("KURA_EMBED_PYTHON", "").strip()
    if env_py:
        candidates.append(Path(env_py))
    candidates.append(DEFAULT_VENV_PYTHON)
    for cand in candidates:
        if cand.is_file() and os.access(cand, os.X_OK):
            return cand
    raise FileNotFoundError(f"embed_venv python not found in {candidates}")


ONNX_CANDIDATES = (
    "onnx/model_quint8_avx2.onnx",
    "onnx/model_quantized.onnx",
    "onnx/model_int8.onnx",
    "onnx/model.onnx",
    "model_quantized.onnx",
    "model.onnx",
)


def resolve_pad_token(model_dir: Path, cfg: dict[str, Any]) -> tuple[int, str]:
    """Resolve padding token ID/string from tokenizer.json added_tokens before config.json."""
    pad_id = int(cfg.get("pad_token_id", 0))
    pad_tok = "[PAD]" if pad_id == 0 else "<pad>"
    tok_path = model_dir / "tokenizer.json"
    if tok_path.is_file():
        tok_meta = json.loads(tok_path.read_text(encoding="utf-8"))
        for at in tok_meta.get("added_tokens", ()):
            content = at.get("content")
            if content in ("[PAD]", "<pad>"):
                return int(at["id"]), str(content)
    return pad_id, pad_tok


def cache_key_for_text(model_name: str, text: str) -> str:
    """Return SHA-256 cache key; isolate non-default models from legacy MiniLM hashes."""
    norm = (model_name or "all-MiniLM-L6-v2").strip()
    payload = text if norm == "all-MiniLM-L6-v2" else f"{norm}\0{text}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def resolve_onnx_path(model_dir: Path, explicit_onnx: str | None = None) -> Path:
    """Resolve ONNX model file inside `model_dir` in preferred quantized order."""
    if explicit_onnx:
        p = Path(explicit_onnx)
        if not p.is_absolute():
            p = model_dir / p
        if p.is_file():
            return p
        raise FileNotFoundError(f"ONNX model file not found: {p}")
    for rel in ONNX_CANDIDATES:
        p = model_dir / rel
        if p.is_file():
            return p
    raise FileNotFoundError(f"no ONNX model found under {model_dir} (checked {ONNX_CANDIDATES})")


def resolve_model_dir(explicit: str | None = None) -> Path:
    """Resolve local ONNX embedding model directory (defaults to cached all-MiniLM-L6-v2)."""
    if explicit:
        p = Path(explicit)
        if p.is_dir():
            return p
        raise FileNotFoundError(f"model directory not found: {p}")
    env_dir = os.environ.get("KURA_EMBED_MODEL_DIR", "").strip()
    if env_dir and Path(env_dir).is_dir():
        return Path(env_dir)
    matches = sorted(glob.glob(DEFAULT_MODEL_GLOB))
    for m in matches:
        p = Path(m)
        if (p / "tokenizer.json").is_file() and any((p / rel).is_file() for rel in ONNX_CANDIDATES):
            return p
    raise FileNotFoundError(f"all-MiniLM-L6-v2 snapshot not found under {DEFAULT_MODEL_GLOB}")


class LocalEmbedServer:
    """Context manager running bench/embed_server.py via embed_venv on 127.0.0.1:0."""

    def __init__(
        self,
        *,
        python_path: Path | None = None,
        cache_db: Path | None = None,
        threads: int = 2,
        pool_size: int = 8,
        startup_timeout: float = 60.0,
    ) -> None:
        self.python_path = resolve_embed_python(str(python_path) if python_path else None)
        self.cache_db = cache_db or DEFAULT_CACHE_DB
        self.threads = threads
        self.pool_size = pool_size
        self.startup_timeout = startup_timeout
        self.proc: subprocess.Popen[str] | None = None
        self.host = "127.0.0.1"
        self.port = 0
        self.url = ""

    def __enter__(self) -> LocalEmbedServer:
        cmd = [
            str(self.python_path),
            str(Path(__file__).resolve()),
            "--host",
            "127.0.0.1",
            "--port",
            "0",
            "--threads",
            str(self.threads),
            "--pool-size",
            str(self.pool_size),
            "--cache-db",
            str(self.cache_db),
        ]
        self.proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        assert self.proc.stderr is not None
        deadline = time.monotonic() + self.startup_timeout
        line = ""
        while time.monotonic() < deadline:
            line = self.proc.stderr.readline()
            if line:
                m = re.search(r"http://([^:\s]+):(\d+)/embed", line)
                if m:
                    self.host = m.group(1)
                    self.port = int(m.group(2))
                    self.url = f"http://{self.host}:{self.port}/embed"
                    return self
            if self.proc.poll() is not None:
                break
        rest = self.proc.stderr.read() if self.proc.stderr else ""
        self.proc.kill()
        raise RuntimeError(f"embed_server failed to start: {line!r} {rest!r}")

    def __exit__(self, *_exc: object) -> None:
        if self.proc is not None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5.0)
            self.proc = None

    def health(self) -> dict[str, Any]:
        conn = http.client.HTTPConnection(self.host, self.port, timeout=10.0)
        try:
            conn.request("GET", "/health")
            resp = conn.getresponse()
            return json.loads(resp.read().decode("utf-8"))
        finally:
            conn.close()


class _OnnxEmbedder:
    """Thread-safe ONNX embedding session pool backed by SQLite SHA-256 vector cache."""

    def __init__(
        self,
        model_dir: Path,
        cache_db: Path,
        *,
        onnx_file: str | None = None,
        model_name: str = "",
        threads: int = 2,
        pool_size: int = 8,
        batch_size: int = 64,
    ) -> None:
        import numpy as np  # noqa: PLC0415
        import onnxruntime as ort  # noqa: PLC0415
        import tokenizers  # noqa: PLC0415

        self._np = np
        self._batch_size = max(1, batch_size)
        self._model_dir = model_dir
        self._db_lock = threading.Lock()
        self._query_lock = threading.Lock()

        cfg_path = model_dir / "config.json"
        cfg: dict[str, Any] = {}
        if cfg_path.is_file():
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        self.dim = int(cfg.get("hidden_size", EMBED_DIM))
        self.model_name = (model_name or "all-MiniLM-L6-v2").strip()
        self._default_model = self.model_name == "all-MiniLM-L6-v2"

        onnx_path = resolve_onnx_path(model_dir, onnx_file)
        tok_path = model_dir / "tokenizer.json"
        pad_id, pad_tok = resolve_pad_token(model_dir, cfg)

        def _make_worker() -> tuple[Any, Any, set[str]]:
            opts = ort.SessionOptions()
            opts.intra_op_num_threads = max(1, threads)
            opts.inter_op_num_threads = 1
            opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
            sess = ort.InferenceSession(str(onnx_path), sess_options=opts, providers=["CPUExecutionProvider"])
            in_names = {inp.name for inp in sess.get_inputs()}
            tok = tokenizers.Tokenizer.from_file(str(tok_path))
            tok.truncation = tokenizers.Truncation(max_length=256, strategy="longest_first", direction="right")
            tok.padding = tokenizers.Padding(direction="right", pad_id=pad_id, pad_type_id=0, pad_token=pad_tok, length=None)
            return sess, tok.compile(), in_names

        # Dedicated fast-lane session for small query requests; pool_size=0 reuses it for all requests.
        self._query_worker = _make_worker()
        self._pool: queue.Queue[tuple[Any, Any, set[str]]] | None = queue.Queue() if pool_size > 0 else None
        if self._pool is not None:
            for _ in range(pool_size):
                self._pool.put(_make_worker())

        cache_db.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(cache_db), check_same_thread=False, timeout=30.0)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.execute("CREATE TABLE IF NOT EXISTS embeds (sha256 TEXT PRIMARY KEY, vec BLOB NOT NULL)")
        self._conn.commit()

    def close(self) -> None:
        with self._db_lock:
            self._conn.close()

    def cached_count(self) -> int:
        with self._db_lock:
            row = self._conn.execute("SELECT COUNT(*) FROM embeds").fetchone()
            return int(row[0]) if row else 0

    def _lookup_cache(self, hashes: list[str]) -> dict[str, Any]:
        np = self._np
        found: dict[str, Any] = {}
        uniq = list(dict.fromkeys(hashes))
        with self._db_lock:
            for i in range(0, len(uniq), 400):
                chunk = uniq[i : i + 400]
                placeholders = ",".join("?" for _ in chunk)
                rows = self._conn.execute(
                    f"SELECT sha256, vec FROM embeds WHERE sha256 IN ({placeholders})",
                    chunk,
                ).fetchall()
                for sha, blob in rows:
                    found[sha] = np.frombuffer(blob, dtype=np.float32).copy()
        return found

    def _store_cache(self, items: list[tuple[str, bytes]]) -> None:
        if not items:
            return
        with self._db_lock:
            self._conn.executemany("INSERT OR IGNORE INTO embeds(sha256, vec) VALUES (?, ?)", items)
            self._conn.commit()

    def _run_worker(self, worker: tuple[Any, Any, set[str]], texts: list[str]) -> Any:
        np = self._np
        sess, tok, in_names = worker
        encs = tok.encode_batch(texts)
        input_ids = np.asarray([e.ids for e in encs], dtype=np.int64)
        attn_mask = np.asarray([e.attention_mask for e in encs], dtype=np.int64)
        feeds: dict[str, Any] = {"input_ids": input_ids, "attention_mask": attn_mask}
        if "token_type_ids" in in_names:
            feeds["token_type_ids"] = np.asarray([e.type_ids for e in encs], dtype=np.int64)
        hidden = sess.run(None, feeds)[0]
        mask = attn_mask[:, :, None].astype(np.float32)
        summed = (hidden * mask).sum(axis=1)
        counts = np.clip(mask.sum(axis=1), 1e-9, None)
        pooled = summed / counts
        norms = np.clip(np.linalg.norm(pooled, axis=1, keepdims=True), 1e-12, None)
        return (pooled / norms).astype(np.float32)

    def _encode_batch(self, texts: list[str]) -> Any:
        if self._pool is None or len(texts) <= 4:
            with self._query_lock:
                return self._run_worker(self._query_worker, texts)
        worker = self._pool.get()
        try:
            return self._run_worker(worker, texts)
        finally:
            self._pool.put(worker)

    def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        hashes = [cache_key_for_text(self.model_name, t) for t in texts]
        cached = self._lookup_cache(hashes)

        misses: list[tuple[str, str]] = []
        seen_miss: set[str] = set()
        for sha, txt in zip(hashes, texts):
            if sha not in cached and sha not in seen_miss:
                seen_miss.add(sha)
                misses.append((sha, txt))

        if misses:
            # Sort misses by text length so batches have minimal padding overhead.
            misses.sort(key=lambda item: len(item[1]))
            to_store: list[tuple[str, bytes]] = []
            for i in range(0, len(misses), self._batch_size):
                batch = misses[i : i + self._batch_size]
                vecs = self._encode_batch([item[1] for item in batch])
                for (sha, _), vec in zip(batch, vecs):
                    cached[sha] = vec
                    to_store.append((sha, vec.tobytes()))
            self._store_cache(to_store)

        np = self._np
        out_mat = np.stack([cached[sha] for sha in hashes], axis=0)
        return np.round(out_mat, 6).tolist()


def _make_handler(embedder: _OnnxEmbedder) -> type[BaseHTTPRequestHandler]:
    class EmbedHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: object) -> None:
            return

        def _send_json(self, status: int, payload: dict[str, Any]) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            if self.path.split("?")[0] == "/health":
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "dim": embedder.dim,
                        "model": embedder.model_name,
                        "cached": embedder.cached_count(),
                    },
                )
            else:
                self._send_json(404, {"ok": False, "error": "not found"})

        def do_POST(self) -> None:
            if self.path.split("?")[0] != "/embed":
                self._send_json(404, {"ok": False, "error": "not found"})
                return
            try:
                clen = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                self._send_json(400, {"ok": False, "error": "invalid Content-Length"})
                return
            if clen <= 0 or clen > 32 * 1024 * 1024:
                self._send_json(400, {"ok": False, "error": "invalid body size"})
                return
            raw = self.rfile.read(clen)
            try:
                req = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                self._send_json(400, {"ok": False, "error": "invalid JSON"})
                return
            texts = req.get("texts") if isinstance(req, dict) else None
            if not isinstance(texts, list) or not all(isinstance(t, str) for t in texts):
                self._send_json(400, {"ok": False, "error": "expected {'texts': [str, ...]}"})
                return
            vecs = embedder.embed(texts)
            self._send_json(200, {"embeddings": vecs, "dim": embedder.dim})

    return EmbedHandler


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Local ONNX embedding server with SHA-256 SQLite cache.")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host")
    parser.add_argument("--port", type=int, default=0, help="Bind port (0=ephemeral)")
    parser.add_argument("--threads", type=int, default=2, help="ONNX intra-op thread count per worker")
    parser.add_argument("--pool-size", type=int, default=8, help="Concurrent ONNX worker sessions (0=reuse single query session)")
    parser.add_argument("--batch-size", type=int, default=64, help="ONNX mini-batch size")
    parser.add_argument("--model-dir", default=None, help="Override ONNX model directory")
    parser.add_argument("--onnx-file", default=None, help="Override ONNX file relative to --model-dir")
    parser.add_argument("--model-name", default="", help="Model name reported in /health and cache key")
    parser.add_argument("--cache-db", default=str(DEFAULT_CACHE_DB), help="SQLite SHA-256 cache path")
    args = parser.parse_args(argv)

    model_dir = resolve_model_dir(args.model_dir)
    embedder = _OnnxEmbedder(
        model_dir,
        Path(args.cache_db),
        onnx_file=args.onnx_file,
        model_name=args.model_name,
        threads=args.threads,
        pool_size=args.pool_size,
        batch_size=args.batch_size,
    )

    class _ReusableThreadingServer(ThreadingHTTPServer):
        allow_reuse_address = True
        daemon_threads = True
        request_queue_size = 128

    server = _ReusableThreadingServer((args.host, args.port), _make_handler(embedder))
    bound_host, bound_port = server.server_address[:2]
    print(
        f"kura embed server listening on http://{bound_host}:{bound_port}/embed (model={embedder.model_name}, dim={embedder.dim})",
        file=sys.stderr,
        flush=True,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        embedder.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
