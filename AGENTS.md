# Repository instructions

`kura` is the standalone pure-Blood (`0.0.23`) dual-tier L1 memory (`memories/` + `.cache/kura-memory.sqlite`) and L2 Markdown wiki engine with stdio MCP (15 tools), Streamable HTTP MCP, and a REST JSON API. It must remain completely decoupled from any personal knowledge base data.

## Hard rules

- Never commit personal wiki data, trader handles, wallet research, or secrets. Use synthetic fixtures only.
- Keep every `.blood` and `.py` source file strictly at or below 500 lines.
- Keep `kura_core` and `kura_cli` at zero `blood lint` findings (upstream `bsqlite` advisories are external).
- Write docs, code comments, and Conventional Commit subjects in concise English (no em dashes or en dashes).
- Prefix Blood commands with `export PATH="$HOME/.blood/bin:$PATH"`.

## Rule Enforcement

| Rule | Enforced by |
| --- | --- |
| Every `.blood` and `.py` file `<= 500` lines | `scripts/check_repo_invariants.py` (`line_limit`) |
| Single recall orchestration owner (`prepare_recall_plan` + `assemble_recall_response`) | Architecture (`core/memory_bridge.blood`) + `scripts/check_repo_invariants.py` (`single_recall_owner`) |
| Tokenizer edits auto-invalidate L1 & L2 SQLite indexes | Architecture (`tokenizer_schema_tag()` in `core/tokenize.blood`) + `core/vector_space_tests.blood` |
| Vector space isolation & sync-only resets (`upsert_vector_batch_in_space`, `reset_vector_space_for_sync`) | Architecture (`core/vector_space.blood`) + `scripts/check_repo_invariants.py` (`vector_space_boundary`) |
| `GET /api/search` stays read-only (`rebuild: false, in_memory: false`) | `scripts/check_repo_invariants.py` (`http_get_readonly`) + `app/http_server_tests.blood` |
| No secrets or personal homelab/trader identifiers in repo | `scripts/check_repo_invariants.py` (`no_secrets_or_personal_data`) |
| No em/en dashes in `.blood`/`.py`/`.md` | `scripts/check_repo_invariants.py` (`no_typographic_dashes`) |
| Canonical telemetry rotation name (`.cache/kura-telemetry.jsonl.1`) | `core/telemetry.blood` (`TELEMETRY_PREV_REL`) + `scripts/check_repo_invariants.py` (`canonical_telemetry_rotation`) |
| Zero compiler, ownership, and lint defects | `blood check --all-errors` + `blood lint core/ app/` |
| Latency, RSS, and 8-process CAS concurrency gates | `bench/perf.py --scales 100,1000` (12/12 gates in CI) |
| `llms.txt`, `llms-full.txt`, metadata, links, and static SEO site | `scripts/build_llms_txt.py --check` (CI + Pages workflow) |

## Verification

```sh
export PATH="$HOME/.blood/bin:$PATH"
blood check --all-errors
blood lint core/ app/
python3 scripts/check_repo_invariants.py
blood test
blood build kura_cli.main -o ./kura
python3 scripts/run_e2e.py -v
```
