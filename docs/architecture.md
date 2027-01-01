# Architecture and design

This document explains why `kura` separates knowledge into three layers, how it indexes and ranks Markdown files, and how it guards concurrent writes and network boundaries.

## Why three layers

Putting every instruction, fact, and long research note into one prompt file wastes context tokens and hides contradictions. `kura` splits storage by read frequency and mutation rate.

- **L0 soul (`soul.md` and `soul/<agent>.md`).** Loaded into every session. Keep it under a configurable soft budget (default `8,192` Unicode chars per agent, CJK-fair; configurable via `<root>/kura.json` `limits.soul`, `soul.json`, `KURA_SOUL_WARN_CHARS`, or `kura soul set-budget`). Unified budget evaluation runs across CLI, HTTP, MCP, and on-demand `maintain`; `maintain` emits `soul_budget` action items on overflow.
- **L1 memories (`memories/`).** Short, typed records (`profile`, `preference`, `rule`, `fact`, `procedure`, `episode`, `wiki_pointer`). Soft budgets use Unicode chars (`2,000` body, `1,500` promote hint, `1,000` `why`, `500` `wiki_pointer`) while hard DoS byte ceilings (`16,384 B` body, `8,192 B` `why`, `4,096 B` `wiki_pointer`) reject abusive payloads. Each file lives in a canonical scope bucket (`global`, `project:<host/owner/repo>`, `project:dir:<abs>`, or `agent:<name>`). Unreviewed `candidate` memories expire past a 30-day read-time hard TTL (`CANDIDATE_HARD_TTL_DAYS = 30`) and stay hidden unless `include_archived` is set.
- **L2 wiki (`markets/`, `systems/`, `ops/`, `notes/`).** Longer compiled pages with soft limits (`32,768` chars, `800` lines) and a generous hard DoS byte ceiling (`262,144 B`), connected by Markdown links and wikilinks, indexed by `index.md`, and audited in `log.md`.

All limits live in one module (`core/limits.blood`) and can be customized per workspace in `<root>/kura.json`. When an L1 memory grows past `promote_warn_chars` (default `1,500` chars) or turns into durable reference material, `memory_promote` moves the full text into an L2 page and replaces the memory with a short `wiki_pointer`. Overturned L2 facts stay on disk with `status: superseded` and `superseded_by: <id>` instead of disappearing silently.

## Incremental SQLite caches and CSR indexing

`kura` stores derived metadata and pre-tokenized columns under `.cache/kura.sqlite` (L2, `INDEX_SCHEMA_VERSION = "6"`) and `.cache/kura-memory.sqlite` (L1, `MEMORY_INDEX_SCHEMA_VERSION = "3"`). Both databases use WAL mode and can be deleted at any time because Markdown files remain the source of truth. Search runs over unified CSR in-memory inverted indexes (`L1MemIndex` in `core/mem_index/l1.blood`, `L2MemIndex` in `core/mem_index/l2.blood`).

On each sync, `kura` compares file metadata (`mtime_ns`, `ctime_ns`, `inode`, and `size_bytes`) to skip unchanged files. Only added, modified, or deleted files touch SQLite. If the directory is read-only or `.cache/` is blocked, search falls back to an in-memory SQLite database.

Index schema strings prefix `INDEX_SCHEMA_VERSION` / `MEMORY_INDEX_SCHEMA_VERSION` to a fingerprint of the tokenizer output (`tokenizer_schema_tag()` in `core/tokenize.blood`). Changing English stemming, normalization, or CJK stopword rules changes the signature automatically. Both L1 and L2 indexes then rebuild on the next query without relying on a manual version bump.

## Ranking and abstention

Search combines lexical retrieval with strict concept-coverage gates so irrelevant documents do not leak into agent prompts.

- **Tokenization.** Text is normalized for ASCII case, thousands separators, temperatures (such as `12°C` to `12c`), handles, hex prefixes, and ISO dates. English words pass through lightweight table-driven Porter1 stemming (`core/stem.blood`) and compound splitting. CJK runs emit unigrams and bigrams while splitting only grammatical particles.
- **Scoring.** `kura` computes BM25+ scores from in-memory CSR document-frequency vectors (`Vec<u32>` inside `L1MemIndex` and `L2MemIndex`) with a pure-Blood Okapi BM25 tiebreaker. Verified sections carry higher weight than `## 尚未验证` or `## Unverified gaps` sections.
- **Abstention modes.** `strict` mode (the default) drops weak partial matches and returns zero hits when concept coverage falls below the gate. `recall` mode disables the strict cutoff and keeps low-confidence hits for exploration.
- **Unified recall orchestration.** All recall entry points (CLI, HTTP REST, Streamable HTTP MCP, and `KuraCache`) call `prepare_recall_plan` and `assemble_recall_response` in `core/recall.blood`. This prevents scope validation, mode handling, warning reporting, and budget packing from drifting between transports.
- **Budget packing.** `pack_recall_response` measures encoded JSON bytes for each hit, reserves room for the top-1 wiki hit so low-ranked memories cannot crowd it out, and skips oversized items with `continue` so smaller hits still fit.

## Optional hybrid vector search

`kura` is structured as a four-package Blood workspace: `embed/` (`kura_embed`, `caps: []`, pure-Blood GGUF parsing and BERT/XLM-R kernels), `core/` (`kura_core`, no network caps, zero `allow_ffi`, pure-Blood unified diff in `core/diff.blood`), `runtime/` (`kura_runtime`, `KuraService`, L1/L2 caches, HTTP and local GGUF embedders), and `app/` (`kura_cli`, CLI/HTTP/MCP transports with no direct `bsqlite` dependency). Dense embeddings support two backends:

- **Offline pure-Blood GGUF BERT/XLM-R (`--embed-gguf` / `KURA_EMBED_GGUF` / `kura embed local`).** Parsing, WordPiece/SentencePiece tokenization, and quantized inference live in `embed/gguf.blood`, `embed/tok.blood`, `embed/bert.blood`, and `embed/bert_ops.blood`, wrapped by `runtime/embed/local.blood` (`LocalGgufEmbedder`, atomic work-stealing batching) with zero network I/O and no Python runtime. Wave 5 kernels use single-pass AVX2 dynamic quantization (`dyn_quantize_simd_core`), branchless AVX2 `erf`-GELU and `fast_exp_neg_f32x8` softmax, and pre-widened `i16` GEMM. On Blood `0.0.30`, `std.ReadMap` is `Portable` but not `Shareable` and `std.sync.RwLock` is unavailable, so `BertMeta` keeps its contiguous `layer_bytes` snapshot for lock-free multi-core worker reads.
- **Optional HTTP embedding server (`KURA_EMBED_URL`).** HTTP requests live strictly in `runtime/embed/client.blood` and activate only when `KURA_EMBED_URL` is configured.

- Embeddings are L2-normalized and quantized to signed `i8` bytes inside `.cache/kura-vectors.sqlite`.
- Hybrid mode fuses lexical and cosine rankings using Reciprocal Rank Fusion.
- `vec_meta` stores `local-gguf://<model_name>#<sha16>` (GGUF mode, ignoring `KURA_EMBED_MODEL`) or a `sha256:` digest of `${KURA_EMBED_URL}#${KURA_EMBED_MODEL}` (HTTP mode) alongside the vector dimension.
- Single-item write hooks call `upsert_vector_batch_in_space`, which verifies space key and dimension inside one `BEGIN IMMEDIATE` transaction and refuses to write on mismatch. Only explicit `kura embed sync` calls `reset_vector_space_for_sync` to clear and re-embed stale spaces.

## Snapshot read engine and concurrency

For warm serving (`kura serve` and `kura bench-engine`), `kura` compiles derived SQLite data into immutable zero-SQL in-memory snapshots shared across up to 8 `SO_REUSEPORT` HTTP reactor threads:

- **L1 CSR index (`core/mem_index/l1.blood`).** Scoped `L1MemIndex` CSR posting lists with in-memory document-frequency vectors and hybrid RRF fusion over L1 memories.
- **L2 CSR inverted index (`core/mem_index/l2.blood`, `core/mem_index/l2_query.blood`).** Dense Struct-of-Arrays metadata, CSR posting lists with 32-document Block-Max WAND bounds, precomputed unit-weight BM25+ plus Okapi scores (`post_score` and `post_hits`), multi-cursor advance with pre-scaled `c_cov_ub` bounds, packed `u64` cursor sorting, and 32-byte AVX2 two-byte SIMD phrase/snippet scanning with `need_hits` early abort and per-document `doc_has_num_norm` guards.
- **Vector engine (`core/vector/simd.blood`, `core/vector/bbq.blood`, `core/vector/ivf.blood`).** Contiguous 32-byte padded max-abs `i8` matrix scored with inlined AVX2 `VPMADDWD` (`i16x16.madd`), three-stage asymmetric Better Binary Quantization (`1-bit XOR Hamming -> 4-bit BBQ -> AVX2 VPMADDWD` when `n > 8192 && unfiltered && words == 6` for 384-dim vectors, two-pass `4-bit BBQ` for smaller or filtered sets) at `>= 8,192` vectors, and zero-extra-RAM IVF-Flat cluster probing at `>= 65,536` vectors.
- **Sub-millisecond live updates (`core/mem_index/l2_delta.blood`, `core/validate/fast.blood`).** Single-document writes validate collisions in O(1) against warm `L2MemIndex` + `L2DeltaOverlay` (falling back to indexed SQLite lookups above 256 docs without a warm snapshot), write durably to Markdown and `index.md` under `flock` + `expected_sha256` CAS, and patch `L2DeltaOverlay` immediately without rebuilding the base index while preserving `corpus_n_docs` for accurate BM25+ IDF scoring (compacting cleanly at `L2_DELTA_MAX_DOCS = 32` or on key/alias/wallet changes).
- **SQLite cache boundary (`core/safe_io.blood`).** All read-write `.cache/*.sqlite` opens go through `open_kura_db_rw` / `open_kura_db_path_rw` (symlink checks, 5s busy timeout, and WAL mode), enforced by `scripts/check_repo_invariants.py`.
- **Snapshot cache & HTTP/MCP facade (`runtime/cache.blood`, `runtime/cache_l2.blood`, `runtime/service.blood`).** L1 and L2 snapshot caches live in separate modules, and `runtime/service.blood` (`KuraService`) keeps cache invalidation, lease claims, embedding hooks, and telemetry ordering identical across CLI, REST, and MCP.
- **Daemon-First CLI and caller-driven recall leases (`app/daemon_client.blood`, `app/serve_discovery.blood`, `runtime/recall_leases.blood`).** CLI commands discover a live `kura serve` via `KURA_SERVER_URL` or `<root>/.cache/kura-serve.json` (mode `0600` with random `boot_nonce` verified against `boot_nonce_sha256` on `/health`) with a canonical `root` check (bypassed with `--local`). Read-only calls fall back silently to local execution unless `KURA_SERVER_URL` explicitly rejects auth (`401`/`403`); mutating calls fail closed after connect to avoid duplicate writes. Inside `kura serve`, zero-subprocess `singleflight` leases coordinate L0 soul trim prompts (`[kura:soul_trim_requested base_sha256=...]`) and L1 candidate consolidation prompts (`[kura:memory_consolidate_requested pending_candidates=...]`). Callers submit validated soul proposals via MCP `soul_propose_trim` or `POST /api/soul/proposal` to `.cache/soul-trim-proposal.md` without mutating `soul.md`.
- **Verification layer.** `core/formal_verify_tests.blood` provides state-machine and differential BMW/SIMD proofs; `core/prop_bug_tests.blood` holds bug-regression property tests and 2 native fuzz targets (`fuzz_tokenize_and_frontmatter`, `fuzz_path_confinement`); `embed/fuzz_tests.blood` holds `fuzz_gguf_parser`.
- **Write serialization.** Mutating operations acquire an exclusive advisory `flock` on `.cache/kura-write.lock` or `.cache/kura-memory.lock` opened with `O_NOFOLLOW`.
- **Fail-closed project scopes.** Short repository names such as `my-repo` are rejected rather than guessed. Valid project scopes with zero stored memories return `ok: true` with an explicit warning so callers notice possible path or remote mismatches.

## Current limitations

- When `bsqlite` cannot run `PRAGMA wal_checkpoint(TRUNCATE)` over SQL, `kura` reports `optimized=false` instead of masking the failure.
- `kura serve` supports TCP HTTP on IPv4 loopback or explicit IPv4 addresses. Place a reverse proxy in front if you need TLS termination or IPv6 bindings.
