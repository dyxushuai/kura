"""Offline unit tests for bench/embed_server.py helpers (no HF/ONNX/network needed)."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from bench.embed_server import cache_key_for_text, resolve_onnx_path, resolve_pad_token


class EmbedServerHelpersTest(unittest.TestCase):
    def test_resolve_pad_token_prefers_tokenizer_json_over_lying_config(self) -> None:
        # Matches Xenova/multilingual-e5-small and paraphrase-multilingual-MiniLM-L12-v2,
        # whose config.json reports pad_token_id=0 even though token 0 is <s> and 1 is <pad>.
        with tempfile.TemporaryDirectory(prefix="kura-pad-xlmr-") as td:
            d = Path(td)
            (d / "tokenizer.json").write_text(
                json.dumps({"added_tokens": [{"id": 0, "content": "<s>"}, {"id": 1, "content": "<pad>"}]}),
                encoding="utf-8",
            )
            self.assertEqual(resolve_pad_token(d, {"pad_token_id": 0}), (1, "<pad>"))

    def test_resolve_pad_token_bert_wordpiece_and_fallback(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kura-pad-bert-") as td:
            d = Path(td)
            (d / "tokenizer.json").write_text(
                json.dumps({"added_tokens": [{"id": 0, "content": "[PAD]"}, {"id": 101, "content": "[CLS]"}]}),
                encoding="utf-8",
            )
            self.assertEqual(resolve_pad_token(d, {"pad_token_id": 0}), (0, "[PAD]"))
        with tempfile.TemporaryDirectory(prefix="kura-pad-fb-") as td:
            self.assertEqual(resolve_pad_token(Path(td), {"pad_token_id": 1}), (1, "<pad>"))

    def test_resolve_onnx_path_priority_and_override(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kura-onnx-") as td:
            d = Path(td)
            (d / "onnx").mkdir()
            (d / "onnx" / "model.onnx").write_bytes(b"fp32")
            self.assertEqual(resolve_onnx_path(d), d / "onnx" / "model.onnx")
            (d / "onnx" / "model_int8.onnx").write_bytes(b"i8")
            self.assertEqual(resolve_onnx_path(d), d / "onnx" / "model_int8.onnx")
            (d / "onnx" / "model_quantized.onnx").write_bytes(b"q")
            self.assertEqual(resolve_onnx_path(d), d / "onnx" / "model_quantized.onnx")
            (d / "onnx" / "model_quint8_avx2.onnx").write_bytes(b"avx2")
            self.assertEqual(resolve_onnx_path(d), d / "onnx" / "model_quint8_avx2.onnx")
            self.assertEqual(resolve_onnx_path(d, "onnx/model.onnx"), d / "onnx" / "model.onnx")

    def test_cache_key_isolates_non_default_models(self) -> None:
        k_default = cache_key_for_text("all-MiniLM-L6-v2", "hello")
        k_empty = cache_key_for_text("", "hello")
        k_me5 = cache_key_for_text("multilingual-e5-small", "hello")
        k_pmm = cache_key_for_text("paraphrase-multilingual-MiniLM-L12-v2", "hello")
        self.assertEqual(k_default, k_empty)
        self.assertNotEqual(k_default, k_me5)
        self.assertNotEqual(k_me5, k_pmm)


if __name__ == "__main__":
    unittest.main()
