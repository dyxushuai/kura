# How kura compares

This page compares `kura` with three common ways teams store context for AI coding agents: static prompt files alone, runtime-hosted local MCP memory servers, and database or cloud-backed agent memory platforms.

## Side-by-side comparison

| Dimension | Static prompt files (`CLAUDE.md`, `AGENTS.md`, `.cursor/rules`) | `kura` | Runtime-hosted local MCP servers (for example `basic-memory`, `mcp-memory-service`) | Database or cloud memory platforms (for example `Mem0`, `Zep`, `Graphiti`) |
| --- | --- | --- | --- | --- |
| Source of truth | Plain Markdown files edited by hand | Plain Markdown files (L0 soul, L1 memories, L2 wiki) with Git history | Local Markdown or embedded database, varies by tool | External graph, vector, relational DB, or hosted API |
| Runtime dependencies | None | One native binary (Blood `0.0.28`), SQLite metadata caches and CSR in-memory indexes under `.cache/` | Python or Node.js runtime and package environment | External services, containers, or hosted API keys |
| Concurrent write safety | Manual edits can overwrite changes | Exclusive `flock`, `expected_sha256` CAS, unified diff on `409` conflict | Varies by server; many use last-write-wins | Database transactions and API concurrency control |
| Cross-agent rule sync | Copy rules manually into each agent file | Built-in `kura soul` syncs 9 agent presets with drift checks | Not usually included | Prompt injection through SDK or API layer |
| Precision and abstention | Always loaded into prompt | `strict` mode drops weak matches; `recall` mode keeps low-confidence hits | Varies; many return top-K matches regardless of relevance | Varies; typically score-thresholded vector or graph retrieval |
| Offline privacy | Fully local | Fully local by default; optional offline pure-Blood GGUF (`--embed-gguf` / `KURA_EMBED_GGUF`) or HTTP `KURA_EMBED_URL` in `kura_cli` | Usually local unless external LLM or embedder keys are set | Cloud-hosted by default or self-hosted multi-service stack |
| MCP transports | Not applicable | Streamable HTTP `/mcp`, plus local REST `/api/*` and daemon-first CLI | Usually `stdio`; HTTP varies by project | SDK/REST primary; MCP often added as a wrapper |
| Readability and recovery | Edit directly in any editor | Delete `.cache/` anytime and rebuild from Markdown | Depends on whether Markdown or SQL is primary | Requires DB export or admin tooling |

Note: This table compares architecture and operational model only. Run the reproducible suites in [Benchmarks](../bench/README.md) to measure retrieval and latency on your own hardware.

## Measured engine performance (25,000 docs)

Five interleaved rounds against tuned Apache Lucene 10.1.0 (JDK 21 Panama Vector SIMD + `MMapDirectory` + `forceMerge(1)` + HNSW) and LanceDB 0.42.1 (Rust/Arrow FTS + IVF-PQ + RRF), 0 errors. Full tables and min-max ranges live in [Benchmarks](../bench/README.md).

| Engine | Build (ms) | Peak RSS (MB) | Update `p50` (ms) | Lex `p50` / `c8` QPS | Vec `p50` / `Recall@10` | Hybrid `p50` (ms) |
| --- | ---: | ---: | ---: | --- | --- | ---: |
| `kura` (direct) | `1,952.3` | `108.1` | `0.80` | `0.090 ms` / `28,281` | `0.211 ms` / `0.9700` | `0.439` |
| `kura-http` | `1,877.3` | `106.0` | `6.99` | `0.198 ms` / `4,986` | `0.553 ms` / `0.9700` | `0.991` |
| Lucene 10.1.0 | `11,527.0` | `658.0` | `26.37` | `0.099 ms` / `40,535` | `0.535 ms` / `0.4190` | `0.953` |
| LanceDB 0.42.1 | `2,591.2` | `582.9` | `9.55` | `1.580 ms` / `3,251` | `2.233 ms` / `0.2043` | `4.616` |

`kura` direct beats both rivals on single-query `p50` across lex, vec, and hybrid on NFCorpus, SciFact, and `scale_25k`, updates, peak RSS, and vector `Recall@10` (`0.9700`). On the busy 5-round host (load `> 25`), Lucene 10.1.0 led `scale_25k` `c8` concurrent lexical QPS (`40,535` vs `28,281`), whereas on an idle Ryzen 7 8845HS host `kura` direct reached `56,365 QPS` (and `100K` IVF-Flat reached `0.270 ms` lex / `0.285 ms` vec / `0.983 ms` hybrid with `Recall@10 = 0.2967` on high-noise synthetic data). LanceDB builds pure Arrow tables faster on small corpora (`246` / `359 ms` vs `1,403` / `1,060 ms`).

## Why split L0, L1, and L2

Static prompt files work well for short, always-on rules, but growing them into project handbooks wastes tokens in every session. Pure vector memory stores handle recall at scale, but they hide facts behind opaque database rows that engineers cannot review in a Git diff.

`kura` separates always-on instructions (`soul.md`, `8,192` chars soft budget), short scoped memories (`memories/`, `2,000` chars soft / `16 KB` hard), and compiled reference pages (`markets/`, `systems/`, `ops/`, `notes/`, `32,768` chars soft / `256 KB` hard), all configurable in `<root>/kura.json`. Agents read short memories first and promote durable material into linked Markdown wiki pages.

## When not to use kura

Do not choose `kura` if your primary requirement is one of the following:

- **Shared multi-user cloud memory.** `kura` targets single-user local workspaces and uses advisory `flock` on local filesystems.
- **Distributed corpora beyond one host.** `kura` stores derived SQLite metadata caches, CSR in-memory inverted indexes, and optional quantized `i8` vector indexes on a single machine. Large multi-million-document search clusters need a distributed search engine.
- **Multimodal or binary asset RAG.** `kura` indexes UTF-8 Markdown files only. It does not parse PDFs, images, audio, or video.
- **Environments where you cannot run Blood `0.0.28` or build a local binary.** Building from source requires the Blood `0.0.28` toolchain described in the [README](../README.md).
