#!/usr/bin/env python3
"""Export a quantized BERT/XLM-R ONNX model + SentencePiece Unigram tokenizer to GGUF v3.

Pure Python stdlib + numpy. Packs all weights and tokenizer lookup tables so the
Blood runtime can mmap the file once and run zero-copy inference with no Python.
"""

from __future__ import annotations

import argparse
import base64
import json
import struct
import sys
from pathlib import Path
from typing import Any

import numpy as np

GGUF_MAGIC = 0x46554747
GGUF_VERSION = 3
GGUF_ALIGNMENT = 32

GGUF_TYPE_UINT32 = 4
GGUF_TYPE_FLOAT32 = 6
GGUF_TYPE_STRING = 8

GGML_TYPE_F32 = 0
GGML_TYPE_I8 = 24
GGML_TYPE_I32 = 26

FNV_OFFSET = 14695981039346656037
FNV_PRIME = 1099511628211
MASK_64 = (1 << 64) - 1

PROJ_MAP = {
    "attention_self_query": "q",
    "attention_self_key": "k",
    "attention_self_value": "v",
    "attention_output_dense": "o",
    "intermediate_dense": "ff1",
    "output_dense": "ff2",
}


def _read_varint(buf: bytes, pos: int) -> tuple[int, int]:
    shift = 0
    val = 0
    while True:
        b = buf[pos]
        pos += 1
        val |= (b & 0x7F) << shift
        if not (b & 0x80):
            return val, pos
        shift += 7


def _parse_fields(buf: bytes, start: int, end: int):
    pos = start
    while pos < end:
        tag, pos = _read_varint(buf, pos)
        field_num = tag >> 3
        wire_type = tag & 7
        if wire_type == 0:
            val, pos = _read_varint(buf, pos)
            yield field_num, wire_type, val
        elif wire_type == 1:
            yield field_num, wire_type, buf[pos : pos + 8]
            pos += 8
        elif wire_type == 2:
            length, pos = _read_varint(buf, pos)
            yield field_num, wire_type, (pos, pos + length)
            pos += length
        elif wire_type == 5:
            yield field_num, wire_type, buf[pos : pos + 4]
            pos += 4
        else:
            raise ValueError(f"unsupported protobuf wire type {wire_type}")


def parse_onnx_graph(onnx_path: Path) -> tuple[list[tuple[str, str, list[str]]], dict[str, np.ndarray]]:
    data = onnx_path.read_bytes()
    nodes: list[tuple[str, str, list[str]]] = []
    inits: dict[str, np.ndarray] = {}
    dtype_map = {1: np.float32, 2: np.uint8, 3: np.int8, 7: np.int64}
    for fn, wt, val in _parse_fields(data, 0, len(data)):
        if fn != 7 or wt != 2:
            continue
        gs, ge = val
        for gfn, gwt, gval in _parse_fields(data, gs, ge):
            if gfn == 1 and gwt == 2:
                op = ""
                name = ""
                ins: list[str] = []
                for nfn, nwt, nval in _parse_fields(data, gval[0], gval[1]):
                    if nfn == 1 and nwt == 2:
                        ins.append(data[nval[0] : nval[1]].decode("utf-8"))
                    elif nfn == 3 and nwt == 2:
                        name = data[nval[0] : nval[1]].decode("utf-8")
                    elif nfn == 4 and nwt == 2:
                        op = data[nval[0] : nval[1]].decode("utf-8")
                nodes.append((op, name, ins))
            elif gfn == 5 and gwt == 2:
                dims: list[int] = []
                dt = 0
                name = ""
                raw: bytes | None = None
                flts: list[float] = []
                i32s: list[int] = []
                i64s: list[int] = []
                for tfn, twt, tval in _parse_fields(data, gval[0], gval[1]):
                    if tfn == 1 and twt == 0:
                        dims.append(int(tval))
                    elif tfn == 1 and twt == 2:
                        k = tval[0]
                        while k < tval[1]:
                            d, k = _read_varint(data, k)
                            dims.append(int(d))
                    elif tfn == 2 and twt == 0:
                        dt = int(tval)
                    elif tfn == 4 and twt == 5:
                        flts.append(struct.unpack("<f", tval)[0])
                    elif tfn == 4 and twt == 2:
                        cnt = (tval[1] - tval[0]) // 4
                        flts.extend(struct.unpack(f"<{cnt}f", data[tval[0] : tval[1]]))
                    elif tfn == 5 and twt == 0:
                        i32s.append(int(tval))
                    elif tfn == 5 and twt == 2:
                        k = tval[0]
                        while k < tval[1]:
                            d, k = _read_varint(data, k)
                            i32s.append(int(d))
                    elif tfn == 7 and twt == 0:
                        i64s.append(int(tval))
                    elif tfn == 7 and twt == 2:
                        k = tval[0]
                        while k < tval[1]:
                            d, k = _read_varint(data, k)
                            i64s.append(int(d))
                    elif tfn == 8 and twt == 2:
                        name = data[tval[0] : tval[1]].decode("utf-8")
                    elif tfn == 9 and twt == 2:
                        raw = data[tval[0] : tval[1]]
                if dt not in dtype_map:
                    continue
                shape = tuple(dims) if dims else ()
                if raw is not None:
                    arr = np.frombuffer(raw, dtype=dtype_map[dt]).reshape(shape)
                elif dt == 1:
                    arr = np.array(flts, dtype=np.float32).reshape(shape)
                elif dt == 7:
                    arr = np.array(i64s, dtype=np.int64).reshape(shape)
                else:
                    arr = np.array(i32s, dtype=dtype_map[dt]).reshape(shape)
                inits[name] = arr
    return nodes, inits


def fnv1a_64(b: bytes) -> int:
    h = FNV_OFFSET
    for byte in b:
        h ^= byte
        h = (h * FNV_PRIME) & MASK_64
    return h


def build_tokenizer_tables(tok_path: Path) -> tuple[dict[str, Any], list[tuple[str, int, list[int], bytes]]]:
    tok_meta = json.loads(tok_path.read_text(encoding="utf-8"))
    norm = tok_meta.get("normalizer", {})
    if norm.get("type") != "Precompiled":
        raise ValueError(f"unsupported normalizer type: {norm.get('type')}")
    pcm = base64.b64decode(norm["precompiled_charsmap"])
    trie_bytes = struct.unpack("<I", pcm[:4])[0]
    if 4 + trie_bytes > len(pcm) or (trie_bytes % 4) != 0:
        raise ValueError("invalid precompiled_charsmap layout")

    model = tok_meta["model"]
    if model.get("type") != "Unigram":
        raise ValueError(f"unsupported tokenizer model type: {model.get('type')}")
    vocab = model["vocab"]
    vocab_len = len(vocab)
    unk_id = int(model.get("unk_id", 3))
    bos_id = 0
    pad_id = 1
    eos_id = 2
    for at in tok_meta.get("added_tokens", ()):
        content = at.get("content")
        if content == "<s>":
            bos_id = int(at["id"])
        elif content in ("<pad>", "[PAD]"):
            pad_id = int(at["id"])
        elif content == "</s>":
            eos_id = int(at["id"])

    strings_buf = bytearray()
    offsets = np.zeros(vocab_len + 1, dtype="<i4")
    scores = np.zeros(vocab_len, dtype="<f4")
    max_piece_bytes = 0
    encoded_pieces: list[bytes] = []
    for idx, (piece, score) in enumerate(vocab):
        pb = piece.encode("utf-8")
        encoded_pieces.append(pb)
        if len(pb) > max_piece_bytes:
            max_piece_bytes = len(pb)
        offsets[idx] = len(strings_buf)
        strings_buf.extend(pb)
        scores[idx] = float(score)
    offsets[vocab_len] = len(strings_buf)

    ht_size = 1
    while ht_size < vocab_len * 2:
        ht_size <<= 1
    ht_mask = ht_size - 1
    ht = np.zeros(ht_size, dtype="<i4")
    for idx, pb in enumerate(encoded_pieces):
        slot = fnv1a_64(pb) & ht_mask
        while ht[slot] != 0:
            slot = (slot + 1) & ht_mask
        ht[slot] = idx + 1

    # Self-check hash table lookup for every vocabulary entry.
    strings_bytes = bytes(strings_buf)
    for idx, pb in enumerate(encoded_pieces):
        slot = fnv1a_64(pb) & ht_mask
        found = -1
        while ht[slot] != 0:
            cand = int(ht[slot]) - 1
            if strings_bytes[int(offsets[cand]) : int(offsets[cand + 1])] == pb:
                found = cand
                break
            slot = (slot + 1) & ht_mask
        if found != idx:
            raise AssertionError(f"hash table self-check failed for token {idx} ({pb!r}): got {found}")

    kv = {
        "kura.tok.kind": "unigram",
        "kura.tok.bos_id": bos_id,
        "kura.tok.pad_id": pad_id,
        "kura.tok.eos_id": eos_id,
        "kura.tok.unk_id": unk_id,
        "kura.tok.vocab_len": vocab_len,
        "kura.tok.max_piece_bytes": max_piece_bytes,
        "kura.tok.ht_mask": ht_mask,
        "kura.tok.charsmap_trie_bytes": trie_bytes,
    }
    tensors = [
        ("tok.charsmap", GGML_TYPE_I8, [len(pcm)], pcm),
        ("tok.strings", GGML_TYPE_I8, [len(strings_bytes)], strings_bytes),
        ("tok.offsets", GGML_TYPE_I32, [len(offsets)], offsets.tobytes()),
        ("tok.scores", GGML_TYPE_F32, [len(scores)], scores.tobytes()),
        ("tok.ht", GGML_TYPE_I32, [len(ht)], ht.tobytes()),
    ]
    return kv, tensors


def _gguf_str(s: str) -> bytes:
    b = s.encode("utf-8")
    return struct.pack("<Q", len(b)) + b


def _gguf_kv(key: str, val: Any) -> bytes:
    out = _gguf_str(key)
    if isinstance(val, str):
        out += struct.pack("<I", GGUF_TYPE_STRING) + _gguf_str(val)
    elif isinstance(val, float):
        out += struct.pack("<If", GGUF_TYPE_FLOAT32, val)
    elif isinstance(val, int):
        out += struct.pack("<II", GGUF_TYPE_UINT32, val)
    else:
        raise TypeError(f"unsupported KV type for {key}: {type(val)}")
    return out


def _align_pad(n: int, align: int = GGUF_ALIGNMENT) -> int:
    rem = n % align
    return 0 if rem == 0 else align - rem


def write_gguf_v3(out_path: Path, kvs: list[tuple[str, Any]], tensors: list[tuple[str, int, list[int], bytes]]) -> None:
    for name, _, _, _ in tensors:
        if len(name.encode("utf-8")) > 63:
            raise ValueError(f"tensor name exceeds 63 bytes: {name}")

    hdr = bytearray()
    hdr.extend(struct.pack("<IIQQ", GGUF_MAGIC, GGUF_VERSION, len(tensors), len(kvs)))
    for k, v in kvs:
        hdr.extend(_gguf_kv(k, v))

    offset = 0
    for name, ggml_type, dims, raw in tensors:
        hdr.extend(_gguf_str(name))
        hdr.extend(struct.pack("<I", len(dims)))
        for d in dims:
            hdr.extend(struct.pack("<Q", d))
        hdr.extend(struct.pack("<IQ", ggml_type, offset))
        offset += len(raw) + _align_pad(len(raw))

    hdr.extend(b"\x00" * _align_pad(len(hdr)))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = out_path.with_suffix(out_path.suffix + ".tmp")
    with tmp_path.open("wb") as f:
        f.write(hdr)
        for _, _, _, raw in tensors:
            f.write(raw)
            pad = _align_pad(len(raw))
            if pad:
                f.write(b"\x00" * pad)
    tmp_path.replace(out_path)


def export_model(model_dir: Path, out_path: Path, model_name: str, max_seq_len: int) -> None:
    cfg = json.loads((model_dir / "config.json").read_text(encoding="utf-8"))
    onnx_path = model_dir / "onnx" / "model_quantized.onnx"
    if not onnx_path.is_file():
        onnx_path = model_dir / "model_quantized.onnx"
    if not onnx_path.is_file():
        raise FileNotFoundError(f"quantized ONNX model not found under {model_dir}")

    nodes, inits = parse_onnx_graph(onnx_path)
    hidden = int(cfg["hidden_size"])
    layers = int(cfg["num_hidden_layers"])
    heads = int(cfg["num_attention_heads"])
    ffn = int(cfg["intermediate_size"])
    max_pos = int(cfg["max_position_embeddings"])
    eps = float(cfg.get("layer_norm_eps", 1e-12))
    vocab_size = int(inits["embeddings.word_embeddings.weight_quantized"].shape[0])

    we_q = np.ascontiguousarray(inits["embeddings.word_embeddings.weight_quantized"], dtype=np.uint8)
    we_scale = float(inits["embeddings.word_embeddings.weight_scale"])
    we_zp = int(inits["embeddings.word_embeddings.weight_zero_point"])

    pe_f = (
        inits["embeddings.position_embeddings.weight_quantized"][:max_pos].astype(np.float32)
        - float(inits["embeddings.position_embeddings.weight_zero_point"])
    ) * float(inits["embeddings.position_embeddings.weight_scale"])
    te0_f = (
        inits["embeddings.token_type_embeddings.weight_quantized"][0].astype(np.float32)
        - float(inits["embeddings.token_type_embeddings.weight_zero_point"])
    ) * float(inits["embeddings.token_type_embeddings.weight_scale"])
    emb_pos_f32 = np.ascontiguousarray(pe_f + te0_f[None, :], dtype="<f4")

    emb_ln_w = np.ascontiguousarray(inits["embeddings.LayerNorm.weight"], dtype="<f4")
    emb_ln_b = np.ascontiguousarray(inits["embeddings.LayerNorm.bias"], dtype="<f4")

    tensors: list[tuple[str, int, list[int], bytes]] = [
        ("emb.word.q", GGML_TYPE_I8, [hidden, vocab_size], we_q.tobytes()),
        ("emb.pos.f32", GGML_TYPE_F32, [hidden, max_pos], emb_pos_f32.tobytes()),
        ("emb.ln.w", GGML_TYPE_F32, [hidden], emb_ln_w.tobytes()),
        ("emb.ln.b", GGML_TYPE_F32, [hidden], emb_ln_b.tobytes()),
    ]

    w_lookup: dict[tuple[int, str], tuple[str, str, str]] = {}
    for op, name, ins in nodes:
        if op != "MatMulInteger":
            continue
        parts = name.strip("/").split("/")
        layer_idx = int(parts[1].split(".")[1])
        proj_long = "_".join(parts[2:-1])
        if proj_long not in PROJ_MAP:
            raise ValueError(f"unexpected MatMulInteger projection: {name}")
        proj_short = PROJ_MAP[proj_long]
        w_name = ins[1]
        zp_name = ins[3]
        s_name = w_name.replace("_quantized", "_scale")
        w_lookup[(layer_idx, proj_short)] = (w_name, s_name, zp_name)

    if len(w_lookup) != layers * 6:
        raise ValueError(f"expected {layers * 6} MatMulInteger nodes, found {len(w_lookup)}")

    bias_name_map = {
        "q": "attention.self.query.bias",
        "k": "attention.self.key.bias",
        "v": "attention.self.value.bias",
        "o": "attention.output.dense.bias",
        "ff1": "intermediate.dense.bias",
        "ff2": "output.dense.bias",
    }

    for l in range(layers):
        for p in ("q", "k", "v", "o", "ff1", "ff2"):
            w_name, s_name, zp_name = w_lookup[(l, p)]
            zp = inits[zp_name]
            if np.any(zp != 0):
                raise ValueError(f"non-zero weight zero_point in {zp_name}")
            w_orig = inits[w_name]
            if w_orig.dtype != np.int8:
                raise ValueError(f"expected int8 weight for {w_name}, got {w_orig.dtype}")
            in_dim, out_dim = int(w_orig.shape[0]), int(w_orig.shape[1])
            w_t = np.ascontiguousarray(w_orig.T, dtype=np.int8)
            s_vec = np.ascontiguousarray(inits[s_name], dtype="<f4")
            b_vec = np.ascontiguousarray(inits[f"encoder.layer.{l}.{bias_name_map[p]}"], dtype="<f4")
            if s_vec.shape != (out_dim,) or b_vec.shape != (out_dim,):
                raise ValueError(f"shape mismatch for blk.{l}.{p}: s={s_vec.shape} b={b_vec.shape} out={out_dim}")
            tensors.append((f"blk.{l}.{p}.q", GGML_TYPE_I8, [in_dim, out_dim], w_t.tobytes()))
            tensors.append((f"blk.{l}.{p}.s", GGML_TYPE_F32, [out_dim], s_vec.tobytes()))
            tensors.append((f"blk.{l}.{p}.b", GGML_TYPE_F32, [out_dim], b_vec.tobytes()))
        tensors.append((f"blk.{l}.attn_ln.w", GGML_TYPE_F32, [hidden], np.ascontiguousarray(inits[f"encoder.layer.{l}.attention.output.LayerNorm.weight"], dtype="<f4").tobytes()))
        tensors.append((f"blk.{l}.attn_ln.b", GGML_TYPE_F32, [hidden], np.ascontiguousarray(inits[f"encoder.layer.{l}.attention.output.LayerNorm.bias"], dtype="<f4").tobytes()))
        tensors.append((f"blk.{l}.ffn_ln.w", GGML_TYPE_F32, [hidden], np.ascontiguousarray(inits[f"encoder.layer.{l}.output.LayerNorm.weight"], dtype="<f4").tobytes()))
        tensors.append((f"blk.{l}.ffn_ln.b", GGML_TYPE_F32, [hidden], np.ascontiguousarray(inits[f"encoder.layer.{l}.output.LayerNorm.bias"], dtype="<f4").tobytes()))

    tok_kv, tok_tensors = build_tokenizer_tables(model_dir / "tokenizer.json")
    tensors.extend(tok_tensors)

    kvs: list[tuple[str, Any]] = [
        ("general.architecture", "bert"),
        ("general.name", model_name),
        ("bert.vocab_size", vocab_size),
        ("bert.context_length", max_pos),
        ("bert.max_seq_len", max_seq_len),
        ("bert.embedding_length", hidden),
        ("bert.block_count", layers),
        ("bert.attention.head_count", heads),
        ("bert.feed_forward_length", ffn),
        ("bert.attention.layer_norm_epsilon", eps),
        ("kura.embed.word_scale", we_scale),
        ("kura.embed.word_zp", we_zp),
    ]
    for k, v in tok_kv.items():
        kvs.append((k, v))

    write_gguf_v3(out_path, kvs, tensors)
    size_mb = out_path.stat().st_size / (1024 * 1024)
    print(f"OK: wrote {out_path} ({size_mb:.2f} MiB, {len(tensors)} tensors, {len(kvs)} kvs)")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Export quantized BERT/XLM-R ONNX model to GGUF v3 for Kura.")
    parser.add_argument("--model-dir", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--model-name", default="")
    parser.add_argument("--max-seq-len", type=int, default=256)
    args = parser.parse_args(argv)
    name = args.model_name.strip() or args.model_dir.name
    export_model(args.model_dir.resolve(), args.out.resolve(), name, args.max_seq_len)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
