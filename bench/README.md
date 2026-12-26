# Benchmarks

The `bench/` directory contains two reproducible suites: public external retrieval benchmarks (Tier 2) and synthetic scaling and concurrency checks (Tier 3).

All downloaded datasets, embedding caches, and JSON reports live under `.cache/bench/`, which is gitignored.

## Latest measured results

Measured on 2026-12-26 on Linux with commit `9163a65` (`./kura` release build). Hybrid runs use local cached `all-MiniLM-L6-v2` (`model_quint8_avx2.onnx`) quantized to `i8` inside `.cache/kura-vectors.sqlite`.

### Tier 2: BEIR

| Dataset | Docs | Queries | Mode | `nDCG@10` | `Recall@10` | `MRR@10` | `p50` latency | Ref BM25 / Hybrid |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `SciFact` | 5,183 | 300 | Lexical | `0.6800` | `0.8205` | `0.6412` | `25.9 ms` | `0.665` / `0.688` |
| `SciFact` | 5,183 | 300 | Hybrid (`i8`) | `0.7039` | `0.8421` | `0.6667` | `105.0 ms` | `0.665` / `0.688` |
| `NFCorpus` | 3,633 | 323 | Lexical | `0.3265` | `0.1531` | `0.5309` | `12.5 ms` | `0.325` / `0.350` |
| `NFCorpus` | 3,633 | 323 | Hybrid (`i8`) | `0.3517` | `0.1706` | `0.5600` | `29.2 ms` | `0.325` / `0.350` |

### Tier 2: MemoryAgentBench conflict resolution

| Split | Mode | Questions | Top-1 | Top-5 | Stale leaks | Search `p50` |
| --- | --- | --- | --- | --- | --- | --- |
| `factconsolidation_sh_6k` | `id_update` | 100 | `0.9900` | `1.0000` | `0` | `1.27 ms` |
| `factconsolidation_sh_32k` | `id_update` | 100 | `0.9500` | `0.9800` | `0` | `5.44 ms` |
| `factconsolidation_sh_6k` | `forget_save` | 100 | `1.0000` | `1.0000` | `0` | N/A |

Overall `id_update` Top-1 accuracy is `0.9700` with `0` total stale-fact leaks.

### Tier 2: LongMemEval-S (lexical)

Evaluated across all 500 instances (470 positive, 30 `_abs` abstention, 417,355 chunks saved, 8 workers):

- `Recall@5 (min_score=0.0)`: `0.9104` (`Any@5`: `0.9660`, `p50`: `7.53 ms`).
- `Recall@5 (default=0.5)`: `0.2743` (`Abstention rate`: `0.8667`, 26 of 30 `_abs` abstained).

### Tier 3: Scaling and 8-process CAS contention

| Scale | Serve `p50` / `p95` | stdio MCP `p50` / `p95` | Cold CLI `p50` | Inc. L2 / L1 `p50` | `sync-index` rebuild `p50` | `maintain` rebuild `p50` | Peak RSS |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `100` | `1.34` / `2.61 ms` | `1.10` / `2.31 ms` | `5.71 ms` | `10.76` / `5.61 ms` | `22.14 ms` | `47.46 ms` | `12.13 MB` |
| `1,000` | `5.86` / `14.47 ms` | `3.97` / `11.05 ms` | `16.17 ms` | `32.93` / `16.63 ms` | `148.13 ms` | `459.47 ms` | `14.21 MB` |

8-process CAS races (`wiki_race`, `mem_race`, `storm`) passed with zero corruption, and all 12 CI gates passed at the `1,000`-document scale.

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
