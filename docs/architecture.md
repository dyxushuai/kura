# Architecture and design

This document explains why `kura` separates knowledge into three layers, how it indexes and ranks Markdown files, and how it guards concurrent writes and network boundaries.

## Why three layers

Putting every instruction, fact, and long research note into one prompt file wastes context tokens and hides contradictions. `kura` splits storage by read frequency and mutation rate.

- **L0 soul (`soul.md` and `soul/<agent>.md`).** Loaded into every session. Keep it under 4 KB per agent so standing rules stay cheap.
- **L1 memories (`memories/`).** Short, typed records (`profile`, `preference`, `rule`, `fact`, `procedure`, `episode`, `wiki_pointer`). Standard records stay at or below 800 bytes, and `wiki_pointer` records stay at or below 240 bytes. Each file lives in a canonical scope bucket (`global`, `project:<host/owner/repo>`, `project:dir:<abs>`, or `agent:<name>`).
- **L2 wiki (`markets/`, `systems/`, `ops/`, `notes/`).** Longer compiled pages (at most 350 lines and 16 KB) connected by Markdown links and wikilinks, indexed by `index.md`, and audited in `log.md`.

When an L1 memory grows past 600 bytes or turns into durable reference material, `memory_promote` moves the full text into an L2 page and replaces the memory with a short `wiki_pointer`. Overturned L2 facts stay on disk with `status: superseded` and `superseded_by: <id>` instead of disappearing silently.

## Incremental SQLite FTS5 indexing

`kura` stores derived indexes under `.cache/kura.sqlite` (L2) and `.cache/kura-memory.sqlite` (L1). Both databases use WAL mode and can be deleted at any time because Markdown files remain the source of truth.

On each query, `kura` compares file metadata (`mtime`, `ctime`, `inode`, `size`, and token count) to skip unchanged files. Only added, modified, or deleted files touch SQLite and the document-frequency tables (`term_df` and `mem_term_df`). If the directory is read-only or `.cache/` is blocked, search falls back to an in-memory SQLite database.

Index schema strings embed a fingerprint of the tokenizer output (`tokenizer_schema_tag()` in `core/tokenize.blood`). Changing English stemming, normalization, or CJK stopword rules changes the signature automatically. Both L1 and L2 indexes then rebuild on the next query without relying on a manual version bump.

## Ranking and abstention

Search combines lexical retrieval with strict concept-coverage gates so irrelevant documents do not leak into agent prompts.

- **Tokenization.** Text is normalized for ASCII case, thousands separators, temperatures (such as `12°C` to `12c`), handles, hex prefixes, and ISO dates. English words pass through Porter1 stemming and compound splitting. CJK runs emit unigrams and bigrams while splitting only grammatical particles.
- **Scoring.** `kura` computes BM25+ scores from stored `term_df` counts with a pure-Blood Okapi BM25 tiebreaker. Verified sections carry higher weight than `## 尚未验证` or `## Unverified gaps` sections.
- **Abstention modes.** `strict` mode (the default) drops weak partial matches and returns zero hits when concept coverage falls below the gate. `recall` mode disables the strict cutoff and keeps low-confidence hits for exploration.
- **Unified recall orchestration.** All four recall entry points (CLI, stdio MCP, session cache, and HTTP cache) call `prepare_recall_plan` and `assemble_recall_response` in `core/memory_bridge.blood`. This prevents scope validation, mode handling, warning reporting, and budget packing from drifting between transports.
- **Budget packing.** `pack_recall_response` measures encoded JSON bytes for each hit, reserves room for the top-1 wiki hit so low-ranked memories cannot crowd it out, and skips oversized items with `continue` so smaller hits still fit.

## Optional hybrid vector search

`kura_core` declares no network capabilities (`caps: [.Clock, .Fs, .Stdio]`). Optional dense embedding calls live strictly in `app/embed_client.blood` and activate only when `KURA_EMBED_URL` is set.

- Embeddings are L2-normalized and quantized to signed `i8` bytes inside `.cache/kura-vectors.sqlite`.
- Hybrid mode fuses lexical and cosine rankings using Reciprocal Rank Fusion.
- `vec_meta` stores a `sha256:` digest of the endpoint URL and `KURA_EMBED_MODEL` alongside the vector dimension.
- Single-item write hooks call `upsert_vector_batch_in_space`, which verifies space key and dimension inside one `BEGIN IMMEDIATE` transaction and refuses to write on mismatch. Only explicit `kura embed sync` calls `reset_vector_space_for_sync` to clear and re-embed stale spaces.

## Snapshot read engine and concurrency

For warm serving (`kura serve`, `kura mcp`, and `kura bench-engine`), `kura` compiles derived SQLite data into immutable zero-SQL in-memory snapshots shared across up to 8 `SO_REUSEPORT` HTTP reactor threads:

- **L2 CSR inverted index (`core/mem_index_l2*.blood`).** Dense Struct-of-Arrays metadata, CSR posting lists with 32-document Block-Max WAND bounds, precomputed unit-weight BM25+ plus Okapi scores (`post_score` and `post_hits`), multi-cursor advance with pre-scaled `c_cov_ub` bounds, packed `u64` cursor sorting, and 32-byte AVX2 two-byte SIMD phrase/snippet scanning with `need_hits` early abort and per-document `doc_has_num_norm` guards.
- **Vector engine (`core/vec_simd.blood`, `core/vec_bbq.blood`, `core/vec_ivf.blood`).** Contiguous 32-byte padded max-abs `i8` matrix scored with inlined AVX2 `VPMADDWD` (`i16x16.madd`), three-stage asymmetric Better Binary Quantization (`1-bit XOR Hamming -> 4-bit BBQ -> AVX2 VPMADDWD` for unfiltered 384-dim indices above 8,192 vectors, two-pass `4-bit BBQ` for smaller or filtered sets) at `>= 8,192` vectors, and zero-extra-RAM IVF-Flat cluster probing at `>= 65,536` vectors.
- **Sub-millisecond live updates (`core/mem_index_l2_delta.blood`, `core/validate_fast.blood`).** Single-document writes validate collisions in O(1) against warm `L2MemIndex` + `L2DeltaOverlay`, write durably to Markdown and `index.md` under `flock` + `expected_sha256` CAS, and patch `L2DeltaOverlay` immediately without rebuilding the base index (compacting cleanly at `L2_DELTA_MAX_DOCS = 32` or on key/alias/wallet changes).
- **Write serialization.** Mutating operations acquire an exclusive advisory `flock` on `.cache/kura-write.lock` or `.cache/kura-memory.lock` opened with `O_NOFOLLOW`.
- **Fail-closed project scopes.** Short repository names such as `my-repo` are rejected rather than guessed. Valid project scopes with zero stored memories return `ok: true` with an explicit warning so callers notice possible path or remote mismatches.

## Current limitations

- `bsqlite` FTS5 does not support `OR` inside a single `MATCH` expression. Multi-term candidate discovery issues one quoted single-term `MATCH` per unique token.
- When `bsqlite` cannot run FTS5 `'merge'` or `PRAGMA wal_checkpoint(TRUNCATE)` over SQL, `kura` reports `optimized=false` instead of masking the failure.
- `kura serve` supports TCP HTTP on IPv4 loopback or explicit IPv4 addresses. Place a reverse proxy in front if you need TLS termination or IPv6 bindings.
