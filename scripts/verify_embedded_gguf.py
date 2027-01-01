#!/usr/bin/env python3
"""End-to-end verification of pure-Blood embedded GGUF BERT inference inside kura.

Validates:
  1. Tokenizer exact parity vs HuggingFace tokenizers across all wiki markdown files + edge cases.
  2. Cosine similarity parity vs live onnxruntime (model_quantized.onnx).
  3. Cold load_ms, warm single-query p50/min latency, and VmRSS/VmHWM.
  4. Single-binary `kura serve --embed-gguf` E2E hybrid recall with zero Python embed server.
"""

from __future__ import annotations

import argparse
import glob
import http.client
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path


def _read_proc_mem_mb(pid: int) -> dict[str, float]:
    out: dict[str, float] = {}
    status_path = Path(f"/proc/{pid}/status")
    if not status_path.is_file():
        return out
    for line in status_path.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.startswith(("VmRSS:", "VmHWM:", "VmSize:")):
            parts = line.split()
            if len(parts) >= 2:
                out[parts[0].rstrip(":")] = int(parts[1]) / 1024.0
    return out


def _run_kura_local(kura_bin: Path, gguf: Path, texts: list[str], *, tokenize: bool = False, bench: int = 0) -> dict:
    cmd = [str(kura_bin), "embed", "local", "--gguf", str(gguf), "--stdin-json", "--json"]
    if tokenize:
        cmd.append("--tokenize")
    if bench > 0:
        cmd.extend(["--bench", str(bench)])
    res = subprocess.run(
        cmd,
        input=json.dumps(texts, ensure_ascii=False),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    if res.returncode != 0:
        raise RuntimeError(f"kura embed local failed ({res.returncode}): {res.stderr.strip()}")
    return json.loads(res.stdout)


def _http_json(host: str, port: int, method: str, path: str, body: dict | None = None, timeout: float = 120.0) -> tuple[int, dict]:
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        headers = {"Accept": "application/json"}
        payload = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
        conn.request(method, path, body=payload, headers=headers)
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8", errors="replace")
        return resp.status, json.loads(raw) if raw.strip() else {}
    finally:
        conn.close()


def _http_mcp_post(
    host: str,
    port: int,
    body: dict,
    session_id: str | None = None,
    timeout: float = 120.0,
) -> tuple[int, dict[str, str], dict]:
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        headers = {
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
        }
        if session_id:
            headers["Mcp-Session-Id"] = session_id
        payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
        conn.request("POST", "/mcp", body=payload, headers=headers)
        resp = conn.getresponse()
        hdrs = {k.lower(): v for k, v in resp.getheaders()}
        raw = resp.read().decode("utf-8", errors="replace")
        ctype = hdrs.get("content-type", "").lower()
        if ctype.startswith("text/event-stream"):
            data_lines = [ln[5:].lstrip() for ln in raw.splitlines() if ln.startswith("data:")]
            raw = "\n".join(data_lines).strip()
        return resp.status, hdrs, json.loads(raw) if raw.strip() else {}
    finally:
        conn.close()


def _wait_health(port: int, timeout: float = 15.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            st, data = _http_json("127.0.0.1", port, "GET", "/health", timeout=2.0)
            if st == 200 and data.get("ok"):
                return data
        except Exception:
            time.sleep(0.05)
    raise RuntimeError(f"kura serve failed to become healthy on port {port}")


def verify_tokenizer_and_cosine(kura_bin: Path, model_dir: Path, gguf: Path, wiki_dir: Path) -> bool:
    import numpy as np  # noqa: PLC0415
    import onnxruntime as ort  # noqa: PLC0415
    import tokenizers  # noqa: PLC0415

    tok = tokenizers.Tokenizer.from_file(str(model_dir / "tokenizer.json"))
    tok.truncation = tokenizers.Truncation(max_length=256, strategy="longest_first", direction="right")
    tok = tok.compile()

    edge_cases = [
        "blood重写onnx如何？",
        "Kura hybrid search with BM25 and dense vectors",
        "Never invoke kani or cbmc inside Proxmox LXC containers.",
        "中文、英文 mixed 12345 @handle 0xdeadbeef 2026-12-27!",
        "  multiple   spaces\t\nand\nlines  ",
        "ＡＢＣＤ　全角１２３４",
        "天气预报 12°C 混合检索测试",
        "",
    ]
    md_files = sorted(
        f for f in glob.glob(str(wiki_dir / "**" / "*.md"), recursive=True)
        if "/.cache/" not in f and "/.git/" not in f
    )
    all_texts = edge_cases + [Path(f).read_text(encoding="utf-8") for f in md_files]
    got_tok = _run_kura_local(kura_bin, gguf, all_texts, tokenize=True)
    mismatches = 0
    for idx, text in enumerate(all_texts):
        ref_ids = tok.encode_batch([text])[0].ids
        kura_ids = got_tok["token_ids"][idx]
        if ref_ids != kura_ids:
            mismatches += 1
            print(f"TOK_MISMATCH idx={idx} len_ref={len(ref_ids)} len_got={len(kura_ids)} head={text[:40]!r}")
    print(f"[Gate 1 Tokenizer] exact={len(all_texts) - mismatches}/{len(all_texts)} (edge={len(edge_cases)}, wiki_md={len(md_files)}, load_ms={got_tok['load_ms']:.2f})")

    onnx_path = model_dir / "onnx" / "model_quantized.onnx"
    if not onnx_path.is_file():
        onnx_path = model_dir / "model_quantized.onnx"
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = 2
    opts.inter_op_num_threads = 1
    opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    sess = ort.InferenceSession(str(onnx_path), sess_options=opts, providers=["CPUExecutionProvider"])

    parity_texts = [
        "blood重写onnx如何？",
        "Kura hybrid search with BM25 and dense vectors",
        "Never invoke kani or cbmc inside Proxmox LXC containers.",
        "路由器固件升级与配置备份流程",
        "distributed consensus log replication benchmark",
        "多语言向量检索与精确词法融合排序",
    ]
    for f in md_files[:4]:
        parity_texts.append(Path(f).read_text(encoding="utf-8")[:600])

    got_emb = _run_kura_local(kura_bin, gguf, parity_texts, tokenize=False)
    cos_scores: list[float] = []
    max_diffs: list[float] = []
    for idx, text in enumerate(parity_texts):
        enc = tok.encode_batch([text])[0]
        ids = np.array([enc.ids], dtype=np.int64)
        mask = np.array([enc.attention_mask], dtype=np.int64)
        tt = np.array([enc.type_ids], dtype=np.int64)
        hid = sess.run(None, {"input_ids": ids, "attention_mask": mask, "token_type_ids": tt})[0][0]
        ref = hid.mean(axis=0)
        ref = ref / np.linalg.norm(ref)
        vec = np.array(got_emb["embeddings"][idx], dtype=np.float64)
        cos = float(np.dot(ref.astype(np.float64), vec))
        mdiff = float(np.max(np.abs(ref.astype(np.float64) - vec)))
        cos_scores.append(cos)
        max_diffs.append(mdiff)
        print(f"  cos={cos:.6f} max_diff={mdiff:.6f} seq={ids.shape[1]:3d} text={text[:48]!r}")
    min_cos_q = min(cos_scores[:6])
    min_cos_d = min(cos_scores[6:]) if len(cos_scores) > 6 else min_cos_q
    avg_cos = sum(cos_scores) / len(cos_scores)
    print(f"[Gate 2 Cosine] queries_min={min_cos_q:.6f} docs_min={min_cos_d:.6f} avg={avg_cos:.6f} max_abs_diff={max(max_diffs):.6f}")

    # Gate 3: warm latency at ~10 tokens and ~64 tokens (vs ORT on same inputs).
    q_short = "blood重写onnx如何？"
    q_med = " ".join(["Kura hybrid search with BM25 and dense vectors for multilingual wiki recall"] * 4)
    b_short = _run_kura_local(kura_bin, gguf, [q_short], bench=20)
    b_med = _run_kura_local(kura_bin, gguf, [q_med], bench=20)
    ort_times: dict[str, tuple[float, int]] = {}
    for label, q in (("short", q_short), ("med", q_med)):
        for _ in range(3):
            e = tok.encode_batch([q])[0]
            sess.run(None, {"input_ids": np.array([e.ids], dtype=np.int64), "attention_mask": np.array([e.attention_mask], dtype=np.int64), "token_type_ids": np.array([e.type_ids], dtype=np.int64)})
        ts = []
        slen = 0
        for _ in range(20):
            s0 = time.perf_counter()
            e = tok.encode_batch([q])[0]
            slen = len(e.ids)
            sess.run(None, {"input_ids": np.array([e.ids], dtype=np.int64), "attention_mask": np.array([e.attention_mask], dtype=np.int64), "token_type_ids": np.array([e.type_ids], dtype=np.int64)})
            ts.append((time.perf_counter() - s0) * 1000.0)
        ts.sort()
        ort_times[label] = (ts[len(ts) // 2], slen)
    print(f"[Gate 3 Latency] short(seq={ort_times['short'][1]}): kura_p50={b_short['p50_ms']:.2f}ms min={b_short['min_ms']:.2f}ms vs ort_p50={ort_times['short'][0]:.2f}ms")
    print(f"[Gate 3 Latency] med  (seq={ort_times['med'][1]}): kura_p50={b_med['p50_ms']:.2f}ms min={b_med['min_ms']:.2f}ms vs ort_p50={ort_times['med'][0]:.2f}ms")
    return mismatches == 0 and min_cos_q >= 0.995 and min_cos_d >= 0.990 and avg_cos >= 0.996


def verify_single_binary_e2e(kura_bin: Path, gguf: Path, wiki_dir: Path, recall_query: str = "") -> bool:
    tmp_root = Path(tempfile.mkdtemp(prefix="kura-gguf-e2e-"))
    proc: subprocess.Popen[str] | None = None
    try:
        shutil.copytree(wiki_dir, tmp_root / "wiki", ignore=shutil.ignore_patterns(".git", ".cache"))
        tw = tmp_root / "wiki"
        env = dict(os.environ)
        env["KURA_EMBED_URL"] = ""
        env["KURA_EMBED_GGUF"] = ""
        cmd = [
            str(kura_bin),
            "--no-telemetry",
            "serve",
            "--root",
            str(tw),
            "--host",
            "127.0.0.1",
            "--port",
            "0",
            "--allow-unauthenticated",
            "--embed-gguf",
            str(gguf),
        ]
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
        assert proc.stderr is not None
        port = 0
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            line = proc.stderr.readline()
            if "http://127.0.0.1:" in line:
                part = line.split("http://127.0.0.1:")[1]
                port = int(part.split("/")[0])
                break
            if proc.poll() is not None:
                raise RuntimeError(f"kura serve exited early: {line} {proc.stderr.read()}")
        if port == 0:
            raise RuntimeError("could not parse bound port from kura serve stderr")
        health = _wait_health(port)
        mem_idle = _read_proc_mem_mb(proc.pid)
        t0 = time.perf_counter()
        st_sync, sync_resp = _http_json("127.0.0.1", port, "POST", "/api/embed/sync", {"kind": "all"}, timeout=180.0)
        sync_ms = (time.perf_counter() - t0) * 1000.0
        mem_post_sync = _read_proc_mem_mb(proc.pid)

        st_init, init_hdrs, init_resp = _http_mcp_post("127.0.0.1", port, {
            "jsonrpc": "2.0",
            "id": 0,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-11-25",
                "capabilities": {},
                "clientInfo": {"name": "verify-gguf", "version": "1"},
            },
        })
        mcp_sid = init_hdrs.get("mcp-session-id", "")
        if st_init != 200 or not mcp_sid or "result" not in init_resp:
            raise RuntimeError(f"MCP initialize failed: http={st_init} sid={mcp_sid!r} resp={init_resp!r}")
        st_notify, _, _ = _http_mcp_post("127.0.0.1", port, {
            "jsonrpc": "2.0",
            "method": "notifications/initialized",
        }, session_id=mcp_sid)
        if st_notify not in (200, 202, 204):
            raise RuntimeError(f"MCP notifications/initialized failed: http={st_notify}")

        def _mcp_recall(query: str) -> tuple[int, dict]:
            st, _, data = _http_mcp_post("127.0.0.1", port, {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "kura_recall", "arguments": {"query": query, "mode": "strict"}},
            }, session_id=mcp_sid)
            return st, data

        primary_q = recall_query.strip()
        if not primary_q:
            primary_q = "markdown wiki architecture"
        ok_hits = True
        saw_vec_rrf = False
        for q, expect_nonzero in [
            (primary_q, True),
            ("kura markdown wiki architecture", True),
            ("completely unrelated banana smoothie recipe", False),
        ]:
            st_r, r_resp = _mcp_recall(q)
            if st_r != 200:
                ok_hits = False
            text_payload = r_resp.get("result", {}).get("content", [{}])[0].get("text", "{}")
            parsed = json.loads(text_payload)
            mems = parsed.get("memories", [])
            hits = parsed.get("wiki_hits", [])
            reasons = [r for item in (mems + hits) for r in item.get("reasons", [])]
            has_vec = any("vec-rrf" in r or r.startswith("vec") for r in reasons)
            if has_vec:
                saw_vec_rrf = True
            n_hits = len(mems) + len(hits)
            print(f"  recall({q!r}) -> http={st_r} memories={len(mems)} wiki_hits={len(hits)} vec_rrf={has_vec}")
            if expect_nonzero and n_hits == 0:
                ok_hits = False
            if not expect_nonzero and n_hits != 0:
                ok_hits = False

        mem_final = _read_proc_mem_mb(proc.pid)
        print(f"[Gate 4 E2E] health_ver={health.get('version')} sync_http={st_sync} sync_ok={sync_resp.get('ok')} mem={sync_resp.get('mem_synced')} doc={sync_resp.get('doc_synced')} sync_ms={sync_ms:.1f} vec_rrf_seen={saw_vec_rrf}")
        print(f"[Gate 4 RSS] idle={mem_idle} post_sync={mem_post_sync} final={mem_final}")
        return st_sync == 200 and bool(sync_resp.get("ok")) and ok_hits and saw_vec_rrf
    finally:
        if proc is not None:
            proc.terminate()
            try:
                proc.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5.0)
        shutil.rmtree(tmp_root, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify pure-Blood embedded GGUF BERT inference inside kura.")
    parser.add_argument("--kura-bin", type=Path, required=True)
    parser.add_argument("--model-dir", type=Path, required=True)
    parser.add_argument("--gguf", type=Path, required=True)
    parser.add_argument("--wiki-dir", type=Path, required=True)
    parser.add_argument("--recall-query", default="")
    args = parser.parse_args(argv)
    ok_math = verify_tokenizer_and_cosine(args.kura_bin.resolve(), args.model_dir.resolve(), args.gguf.resolve(), args.wiki_dir.resolve())
    ok_e2e = verify_single_binary_e2e(args.kura_bin.resolve(), args.gguf.resolve(), args.wiki_dir.resolve(), args.recall_query)
    print(f"RESULT: math_ok={ok_math} e2e_ok={ok_e2e}")
    return 0 if (ok_math and ok_e2e) else 1


if __name__ == "__main__":
    raise SystemExit(main())
