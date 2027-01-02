# Repository instructions

`kura` is the standalone pure-Blood (`0.0.30`) three-layer engine managing L0 soul (`soul.md` via `kura soul`), L1 memory (`memories/` + `.cache/kura-memory.sqlite`), and L2 Markdown wiki (`.cache/kura.sqlite`, optional `.cache/kura-vectors.sqlite`), served via unified CSR in-memory indexes (`L1MemIndex` / `L2MemIndex`), optional pure-Blood GGUF inference (`kura embed local`, `--embed-gguf`, `KURA_EMBED_GGUF`), Streamable HTTP MCP (`/mcp`, 16 tools), a REST JSON API, and a Daemon-First CLI (`--local` bypass). It must remain completely decoupled from any personal knowledge base data.

## Hard rules

- Never commit personal wiki data, trader handles, wallet research, or secrets. Use synthetic fixtures only.
- Keep every `.blood` and `.py` source file strictly at or below 500 lines.
- Keep `kura_embed`, `kura_core`, `kura_runtime`, and `kura_cli` at zero `blood lint` findings (upstream `bsqlite` advisories are external).
- Write docs, code comments, and Conventional Commit subjects in concise English (no em dashes or en dashes).
- Prefix Blood commands with `export PATH="$HOME/.blood/bin:$PATH"`.

## Rule Enforcement

| Rule | Enforced by |
| --- | --- |
| Every `.blood` and `.py` file `<= 500` lines (including untracked files before `git add`) | `scripts/check_repo_invariants.py` (`line_limit`, `git ls-files --cached --others --exclude-standard`) |
| Single recall orchestration owner (`prepare_recall_plan` + `assemble_recall_response`) | Architecture (`core/recall.blood`) + `scripts/check_repo_invariants.py` (`single_recall_owner`) |
| Single HTTP route table (`KuraHttpExchange` + `register_exchange_routes`), single domain enum SSOT (`core/schema.blood`), and synced Blood/Kura version pins (`workspace.blood`, `core/frontmatter.blood`) | Architecture (`core/schema.blood`, `app/http/exchange.blood`) + `scripts/check_repo_invariants.py` (`single_route_table`, `single_domain_enums`, `single_version_ssot`) |
| Single semantic abstention owner & anisotropic cosine floor | Architecture (`effective_vec_cos_threshold` + `DEFAULT_VEC_COS_THRESHOLD` in `core/vector/rank.blood`) + `scripts/check_repo_invariants.py` (`single_vec_cos_threshold`) + `core/vector/vector_tests.blood` |
| Full-range max-abs `i8` quantization on dense vectors | Architecture (`quantize_l2_i8` in `core/vector/store.blood`) + `core/vector/vector_tests.blood` |
| Tokenizer edits auto-invalidate L1 & L2 SQLite indexes | Architecture (`tokenizer_schema_tag()` in `core/tokenize.blood`) + `core/vector/space_tests.blood` |
| Vector space isolation & sync-only resets (`upsert_vector_batch_in_space`, `reset_vector_space_for_sync`) | Architecture (`core/vector/space.blood`) + `scripts/check_repo_invariants.py` (`vector_space_boundary`) |
| No Blood `0.0.25` / `bsqlite` runtime traps (`i8x32.sdot`, `PRAGMA temp_store`, `VALUES('rebuild')`, `COUNT(*) FROM docs`, `std.tasks`/`std.sys.Net` in `core/`) | `scripts/check_repo_invariants.py` (`blood_runtime_traps`) + `tests/test_e2e_security.py` |
| No filesystem syscalls inside `L2SnapSlot` mutex; unified `StaticEmbedder` across all HTTP shards | Architecture (`runtime/cache.blood`, `runtime/cache_l2.blood`, `app/http/sharded.blood`) + `scripts/check_repo_invariants.py` (`no_syscalls_under_cache_mutex`) |
| Single SQLite RW open boundary (`open_kura_db_rw` / `open_kura_db_path_rw` in `core/safe_io.blood`) | Architecture (`core/safe_io.blood`) + `scripts/check_repo_invariants.py` (`single_sqlite_open_boundary`) |
| `GET /api/search` stays read-only (`rebuild: false, in_memory: false`) | `scripts/check_repo_invariants.py` (`http_get_readonly`) + `app/http/search.blood` + `app/http/server_tests.blood` |
| No secrets or personal homelab/trader identifiers in `.blood`/`.py`/`.md`/`.sh`/`.yml` | `scripts/check_repo_invariants.py` (`no_secrets_or_personal_data`) |
| No em/en dashes in `.blood`/`.py`/`.md`/`.sh`/`.yml` | `scripts/check_repo_invariants.py` (`no_typographic_dashes`) |
| Canonical telemetry rotation name (`.cache/kura-telemetry.jsonl.1`) | `core/telemetry.blood` (`TELEMETRY_PREV_REL`) + `scripts/check_repo_invariants.py` (`canonical_telemetry_rotation`) |
| Multilingual ONNX `embed_server.py` pad-token (`tokenizer.json`) & cache-key isolation | `bench/embed_server.py` (`resolve_pad_token`, `cache_key_for_text`) + `tests/test_e2e_embed_server.py` |
| Zero compiler, ownership, and lint defects | `blood check --all-errors` + `blood lint embed/ core/ runtime/ app/` |
| Formal state-machine, differential BMW/SIMD, and loop-proof tests | `core/formal_verify_tests.blood` (`verify` test dep, 7 tests) + `core/vector/bbq.blood` |
| Bug-regression property tests and 3 native fuzz targets | `core/prop_bug_tests.blood` (`fuzz_tokenize_and_frontmatter`, `fuzz_path_confinement`) + `embed/fuzz_tests.blood` (`fuzz_gguf_parser`) + CI `blood test --fuzz 3s -k fuzz_` |
| Pure-Blood GGUF BERT/XLM-R parity and runtime checks | `embed/bert_tests.blood` + `scripts/verify_embedded_gguf.py` (4 gates: tokenizer, cosine, latency, E2E) |
| Latency, RSS, and 8-process CAS concurrency gates | `bench/perf.py --scales 100,1000` (12/12 gates in CI) |
| `llms.txt`, `llms-full.txt`, metadata, links, stale claims, and static SEO site | `scripts/build_llms_txt.py --check` (CI + Pages workflow) |

## Verification

```sh
export PATH="$HOME/.blood/bin:$PATH"
blood check --all-errors
blood lint embed/ core/ runtime/ app/
python3 scripts/check_repo_invariants.py
python3 scripts/build_llms_txt.py --check
blood test
blood test --fuzz 3s -k fuzz_
blood build kura_cli.main --release --opt 3 --lto thin -o ./kura
python3 scripts/run_e2e.py --bin ./kura -v
```
