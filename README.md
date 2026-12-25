# kura

Pure-Blood (`0.0.23`), zero-`unsafe`, zero-C-FFI Markdown wiki engine with stdio MCP, Streamable HTTP MCP, and a REST JSON API.

`kura` operates on any Markdown wiki directory containing `index.md`, `log.md`, `sources/`, and atomic domain pages (`markets/`, `systems/`, `ops/`, `notes/`). It keeps the engine completely decoupled from your personal knowledge repository and runs standalone or behind Magpie.

## Features

- **CAS optimistic locking (`wiki_write`)**: requires `expected_sha256` on updates (`""` or `"new"` for creates), serializes writes under a fail-closed exclusive advisory `flock` (`.cache/kura-write.lock` opened with `O_NOFOLLOW`), rejects symlinks/dotfiles/disallowed extensions, validates frontmatter/secrets/global uniqueness (including duplicate `wallets` across `active` `entity` pages) before touching disk, and returns a unified diff (`pkg/diff`) on conflict.
- **Collision-free staging (`wiki_inbox_drop`)**: writes `inbox/<YYYYMMDD-HHMMSS>-<agent>-<slug>.md` with `O_CREAT|O_EXCL`, capped agent/slug lengths, symlink checks, failure cleanup, and suffix retries (`-2`, `-3`, ...).
- **Safe `index.md` sync (`sync-index`)**: supports 3 modes (with `--check-index` and `--json` CLI reporting) so hand-curated catalogs are never overwritten:
  1. Auto-generated when `index.md` is missing or contains `<!-- kura:generated-index -->` (sorted by `(domain, kind, id)`).
  2. Partial update when `index.md` contains `<!-- kura:catalog:start -->` and `<!-- kura:catalog:end -->` (preserves surrounding prose).
  3. Preserve-only check when `index.md` has no markers (never overwrites; reports missing page links in `diff_text`).
- **Incremental `bsqlite` FTS5 hybrid search (`wiki_search`)**: WAL-backed `.cache/kura.sqlite` with `mtime`/`ctime`/`inode`/`size`/`tok_count` incremental sync, batch SQLite `IN(...)` sync and incremental DF maintenance, persistent `serve`/MCP snapshot caching, Porter1 stemming and compound subword tokenization, read-only `:memory:` fallback, Lucene-smoothed IDF from `term_df`, BM25+, a pure-Blood Okapi BM25 tiebreaker matching SQLite FTS5 `bm25()`, and verified vs `## 尚未验证` section weighting.
- **Optional local vector hybrid RRF**: setting `KURA_EMBED_URL` enables quantized `i8` vector storage (`.cache/kura-vectors.sqlite`), `POST /api/embed/sync` syncing, and RRF fusion over lexical + dense candidates while keeping `kura_core` strictly network-free.
- **Scoped L1 memory store (`memories/`)**: per-file Markdown records (`profile`, `preference`, `rule`, `fact`, `procedure`, `episode`, `wiki_pointer`) with normalized scopes (`global`, `project:<host/owner/repo>` or `project:dir:<abs>`, `agent:<name>`), dedicated WAL-backed `.cache/kura-memory.sqlite` (schema v1) and `.cache/kura-memory.lock`, secret scanning, byte caps (`800 B` standard, `240 B` `wiki_pointer`), write-time similarity guard (`force` override), CAS updates, soft archive (`memory_forget`), cross-tier `memory_promote`, and budgeted `kura_recall`.
- **MCP server (`mcp`, `mcp --http`, `serve`)**: supports both newline-delimited JSON-RPC 2.0 over stdio and Streamable HTTP (`POST /mcp` JSON/SSE, `202` notifications, `DELETE /mcp` `204`, `GET /mcp` `405`, `OPTIONS /mcp` localhost CORS) via `pkg/http` and `pkg/jsonrpc` (rejects invalid UTF-8 with `-32700`, preserves `-32600` for batch `[]`, caps frame size at `16 MiB`, supports Unicode-escaped keys), MCP protocol versions `2024-11-05`, `2025-03-26`, `2025-06-18`, and `2025-11-25`, normalizing omitted/`null` arguments to `{}`, exposing `resources/list` and `resources/read` (`kura://index`, `kura://log`, `kura://memories`, `kura://page/<id>`), and 15 tools:
  - Wiki (L2): `wiki_search`, `wiki_read`, `wiki_write`, `wiki_inbox_drop`, `wiki_validate`, `wiki_sync_index`, `wiki_maintain`, `wiki_list`, `wiki_log_append`
  - Memory (L1) and bridge: `memory_search`, `memory_save`, `memory_forget`, `memory_list`, `memory_promote`, `kura_recall`
- **Wiki lifecycle, observability & REST API**: `kura init`, `kura list`, `kura log`, `kura memory <save|search|read|list|forget|promote>`, `kura recall`, `kura stats`, plus `/health`, `/api/{pages,search,page,write,inbox,log,validate,maintain,stats}`, `/api/memory/{list,search,save,forget,promote}`, and `/api/recall` on `kura serve`. Every search/recall/write emits a best-effort JSONL event to `.cache/kura-telemetry.jsonl` (`5 MB` rotation, secret-scrubbed query previews, silent no-op on read-only dirs), summarized by `kura stats [--days N] [--json]`, `GET /api/stats`, and `kura maintain` (`telemetry_7d`). Non-loopback binds refuse to start without `--token` (`$KURA_TOKEN`) or `--allow-unauthenticated`; unauthenticated loopback mode rejects non-localhost `Origin` headers with `403`.

## Build, lint, test, and install

Requires Blood `0.0.23` (`~/.blood/bin/blood`; workspace stores live in `<cache>/v1/ws/`):

```sh
export PATH="$HOME/.blood/bin:$PATH"
blood check --all-errors
blood lint core/ app/
blood test
blood build kura_cli.main -o ./kura
install -m 0755 ./kura ~/.local/bin/kura
```

All dependencies (`bsqlite`, `jsonrpc`, `diff`, `html`, `http`, `schedule`, `tls`, `tls.io`) are pinned in `package.lock`. `diff` declares `allow_ffi`/`allow_callbacks` strictly for its optional C-ABI export metadata (0 C sources, 0 linked libraries). `kura_core` stays network-free (`caps: [.Clock, .Fs, .Stdio]`).

## Root resolution and CLI

`kura` resolves the wiki root in order: `--root DIR`, `$KURA_ROOT`, `$WIKI_ROOT`, then `.`.

```sh
kura --version
kura init --root /path/to/wiki --title "My Wiki"
kura list --root /path/to/wiki --domain notes --json
kura log --root /path/to/wiki --verb ingest --summary "added page" --detail "source checked"
kura validate --root /path/to/wiki --strict-graph
kura maintain --root /path/to/wiki --optimize --write-report
kura timer render --root /path/to/wiki
kura search "keyword" --root /path/to/wiki --json
kura read page-id --root /path/to/wiki --json
kura memory save --root /path/to/wiki --scope global --kind rule --text "Concise rule."
kura memory search "rule" --root /path/to/wiki --project github.com/owner/repo --json
kura recall "topic" --root /path/to/wiki --budget 8192 --json
python3 scripts/migrate_magpie_memory.py --magpie-dir ~/.config/magpie/memory --wiki-root /path/to/wiki --dry-run
kura mcp --root /path/to/wiki
kura serve --root /path/to/wiki --host 127.0.0.1 --port 7331
kura mcp --http --root /path/to/wiki --host 127.0.0.1 --port 7331 --token "$KURA_TOKEN"
```

## Scheduled maintenance (`systemd --user`)

`kura maintain --write-report` writes deterministic reports (with a 16-hex content fingerprint) to `.cache/kura-maintenance-latest.{md,json}` and rotates dated history under `.cache/maintenance/kura-YYYY-MM-DD.{md,json}` (keeping the newest 30 per extension).

Install a daily `systemd --user` timer for any wiki directory:

```sh
./scripts/install_timer.sh --root /path/to/wiki
./scripts/install_timer.sh --root /path/to/other --name other --on-calendar "*-*-* 05:30:00"
./scripts/install_timer.sh --name other --uninstall
```

## End-to-end tests

```sh
python3 scripts/run_e2e.py -v
python3 scripts/run_e2e.py --parity-root /path/to/wiki -v
```

The default suite (`test_e2e_kura.py`, `test_e2e_security.py`, `test_e2e_http.py`, `test_e2e_memory.py`, `test_e2e_ranking.py`, and `test_e2e_hybrid.py`) runs solely against isolated synthetic temp directories. Passing `--parity-root` optionally verifies retrieval parity against an external wiki repo that provides `tests/retrieval_eval.json` and `scripts/query_wiki.py`.

## Benchmarks (`bench/`)

Reproducible external and scaling harnesses live under `bench/` (datasets and embedding caches are gitignored under `.cache/bench/`):

- **Tier 2 external benchmarks (`bench/run_tier2.py`)**: BEIR (`SciFact`, `NFCorpus`), `LongMemEval-S` (500 instances, optional `--hybrid` via `bench/embed_server.py`), and `MemoryAgentBench` conflict-resolution subsets.
- **Tier 3 scaling and concurrency (`bench/perf.py`)**: synthetic `100`, `1,000`, and `10,000` doc + memory benchmarks (persistent `serve` vs CLI cold latency, incremental sync, cold rebuild, peak RSS) and 8-process CAS write contention races.

See [bench/README.md](bench/README.md) for usage and architectural trigger thresholds.

## Magpie MCP registration

Stdio (default, managed by Magpie):

```sh
magpie library mcp add wiki "$HOME/.local/bin/kura" agents=agy,claude,codex --local -- mcp --root /path/to/wiki
```

Or Streamable HTTP (pointing Magpie at a running `kura serve` instance):

```sh
magpie library mcp add wiki http://127.0.0.1:7331/mcp agents=agy,claude,codex --local
```

## Current limits

- `bsqlite` FTS5 does not support `OR` in `MATCH`, so multi-term candidate discovery issues one quoted single-term `MATCH` per unique token.
- When `bsqlite` cannot execute FTS5 `'merge'` or `PRAGMA wal_checkpoint(TRUNCATE)` over SQL, `kura` reports `optimized=false` instead of masking the failure.
