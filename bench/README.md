# Tier 2 Public External Benchmarks (`kura/bench`)

Reproducible Tier 2 evaluation harnesses driving the compiled `kura` binary (`kura sync-index`, `kura memory save`, `kura memory forget`, and persistent `kura serve --host 127.0.0.1 --port 0` REST endpoints) inside isolated temporary directories.

All downloaded datasets, embedding caches, and JSON reports live strictly under `kura/.cache/bench/` (gitignored via `.cache/`).

## Suites

1. **BEIR (`run_beir.py`)**: `SciFact` and `NFCorpus` (`nDCG@10`, `Recall@10`, `MRR@10`) via `GET /api/search?min_score=0.0&top=10`. Compares against published BEIR baselines (Thakur et al., 2021):
   - `SciFact`: Lucene BM25 `0.665`, `BM25+CE` (`hybrid_ref`) `0.688`
   - `NFCorpus`: Lucene BM25 `0.325`, `BM25+CE` (`hybrid_ref`) `0.350`
   - Supports `--hybrid` / `--embed-url` (`POST /api/embed/sync` with `kind="doc"`).
2. **LongMemEval-S (`run_longmemeval.py`)**: Full 500-instance `longmemeval_s_cleaned.json` (470 positive retrieval instances, 30 `_abs` abstention instances). Chunks sessions into `<= 750` B L1 episode memories (`<= 800` B limit) and queries `POST /api/memory/search` at `min_score=0.5` (default) and `min_score=0.0`. Supports `--hybrid` / `--embed-url` (`POST /api/embed/sync` with `kind="mem"`).
3. **MemoryAgentBench `Conflict_Resolution` (`run_memoryagentbench.py`)**: Evaluates `ai-hyz/MemoryAgentBench` (`factconsolidation_sh_6k`, `factconsolidation_sh_32k`) under explicit state updates (`kura memory save --id` and `kura memory forget` + `kura memory save`), measuring post-update Top-1/Top-5 accuracy and stale-fact leak rate via `POST /api/memory/search` and `POST /api/recall`.
4. **Local ONNX Embedding Server (`embed_server.py`)**: Serves local cached `all-MiniLM-L6-v2` (`model_quint8_avx2.onnx`) via `kura/.cache/embed_venv/bin/python` on `127.0.0.1:0` (`POST /embed`, `GET /health`) with persistent SHA-256 SQLite caching at `.cache/bench/embed_cache.sqlite`.

## Running

```sh
# Pure lexical Tier 2 suite (writes .cache/bench/tier2_report.json)
python3 -m bench.run_tier2 --json

# Pure lexical + triggered local vector hybrid comparison
python3 -m bench.run_tier2 --hybrid

# Hybrid-only BEIR + LongMemEval-S
python3 -m bench.run_tier2 --hybrid-only

# Individual suites
python3 -m bench.run_beir [--hybrid]
python3 -m bench.run_longmemeval --workers 8 [--hybrid]
python3 -m bench.run_memoryagentbench
```

## Architectural Trigger Rule

Evaluated automatically by `bench/run_tier2.py`:

- `trigger_longmemeval = (longmemeval_lexical_recall_at_5_default < 0.80)`
- `trigger_beir = max((0.688 - scifact_ndcg10) / 0.688, (0.350 - nfcorpus_ndcg10) / 0.350) > 0.15`
- `triggered = trigger_longmemeval or trigger_beir`
