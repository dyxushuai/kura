# Benchmarks

The `bench/` directory contains two reproducible suites: public external retrieval benchmarks (Tier 2) and synthetic scaling and concurrency checks (Tier 3).

All downloaded datasets, embedding caches, and JSON reports live under `.cache/bench/`, which is gitignored.

## Tier 2 external suites

Each script starts the compiled `kura` binary on `127.0.0.1:0` against an isolated temporary directory.

- **BEIR (`bench/run_beir.py`).** Evaluates `SciFact` and `NFCorpus` (`nDCG@10`, `Recall@10`, `MRR@10`) via `GET /api/search?min_score=0.0&top=10`. Reference baselines from Thakur et al. (2021):
  - `SciFact`: Lucene BM25 `0.665`, BM25 plus cross-encoder `0.688`.
  - `NFCorpus`: Lucene BM25 `0.325`, BM25 plus cross-encoder `0.350`.
- **LongMemEval-S (`bench/run_longmemeval.py`).** Evaluates all 500 instances of `longmemeval_s_cleaned.json` (470 positive, 30 `_abs` abstention). Chunks sessions into L1 episode memories of at most 750 bytes and queries `POST /api/memory/search` at `min_score=0.5` and `min_score=0.0`.
- **MemoryAgentBench (`bench/run_memoryagentbench.py`).** Evaluates `ai-hyz/MemoryAgentBench` (`factconsolidation_sh_6k` and `factconsolidation_sh_32k`) with explicit state updates, reporting post-update Top-1 and Top-5 accuracy and stale-fact leak rate.
- **Local ONNX embedding server (`bench/embed_server.py`).** Serves cached `all-MiniLM-L6-v2` (`model_quint8_avx2.onnx`) on `127.0.0.1:0` (`POST /embed`, `GET /health`) with persistent SHA-256 caching in `.cache/bench/embed_cache.sqlite`.

### Run Tier 2

```sh
# Lexical-only suite (writes .cache/bench/tier2_report.json)
python3 -m bench.run_tier2 --json

# Lexical plus local vector hybrid comparison
python3 -m bench.run_tier2 --hybrid

# Individual suites
python3 -m bench.run_beir --hybrid
python3 -m bench.run_longmemeval --workers 8 --hybrid
python3 -m bench.run_memoryagentbench
```

## Tier 3 scaling and contention

`bench/perf.py` generates synthetic wiki and memory corpora at `100`, `1,000`, and `10,000` documents, measures warm persistent `serve`, stdio MCP, cold CLI latency, incremental sync, cold rebuild, peak RSS, and runs 8-process CAS write races.

```sh
KURA_NO_TELEMETRY=1 python3 bench/perf.py --bin ./kura --scales 100,1000
KURA_NO_TELEMETRY=1 python3 bench/perf.py --bin ./kura --scales 10000
```

CI enforces all 12 performance gates at the `1,000`-document scale (for example warm persistent `p50 <= 15 ms`, `p95 <= 35 ms`, peak RSS `<= 32 MB`, and zero corruption under 8-process CAS races).

## Hybrid trigger thresholds

`bench/run_tier2.py` evaluates whether vector search is warranted using these rules:

- `trigger_longmemeval = (longmemeval_lexical_recall_at_5_default < 0.80)`
- `trigger_beir = max((0.688 - scifact_ndcg10) / 0.688, (0.350 - nfcorpus_ndcg10) / 0.350) > 0.15`
- `triggered = trigger_longmemeval or trigger_beir`
