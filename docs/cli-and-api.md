# CLI, MCP, and HTTP reference

This reference lists environment variables, CLI commands, MCP tools, resource URIs, and HTTP routes implemented in `kura 0.4.2`.

## Root resolution

`kura` resolves the knowledge directory root in this order:

1. `--root DIR`
2. `KURA_ROOT`
3. `WIKI_ROOT`
4. Current working directory (`.`)

## Environment variables

| Variable | Default | Purpose |
| --- | --- | --- |
| `KURA_ROOT` | unset | Default wiki root directory if `--root` is omitted. |
| `WIKI_ROOT` | unset | Fallback wiki root directory if `KURA_ROOT` is unset. |
| `KURA_TOKEN` | empty | Bearer token required by `kura serve` when authenticating requests (and sent by Daemon-First CLI when `auth_required` is true). |
| `KURA_NO_TELEMETRY` | unset | Set to `1`, `true`, or `yes` (case-insensitive) to disable local JSONL telemetry writes. |
| `KURA_SERVER_URL` | unset | Optional explicit daemon base URL for Daemon-First CLI discovery (checked before `<root>/.cache/kura-serve.json`). |
| `KURA_EMBED_URL` | empty | Optional HTTP embedding endpoint (`POST` returning `{"embeddings": [[...]]}`). |
| `KURA_EMBED_MODEL` | empty | Optional model name combined with `KURA_EMBED_URL` as `${url}#${model}` and hashed into `vec_meta.space_key` (`sha256:`). Ignored in GGUF mode, which uses `local-gguf://<model_name>#<sha16>`. |
| `KURA_EMBED_GGUF` | empty | Optional path to a quantized BERT/XLM-R GGUF v3 model for zero-HTTP in-process inference (`embed local`, `embed sync`, `serve`). |
| `KURA_SOUL_CONFIG` | `~/.config/kura/soul.json` | Override path for the `kura soul` configuration file. |
| `KURA_SOUL_WARN_CHARS` | `8192` | Default L0 soul soft warning budget in Unicode characters (`0` disables warnings; invalid values exit `2`; overridden by `--warn-chars` / `--soul-warn-chars`). |
| `KURA_SOUL_WARN_BYTES` | unset | Optional legacy L0 soul byte-mode override (`0` disables warnings; invalid values exit `2`; overridden by `--warn-bytes` / `--soul-warn-bytes`). |

## CLI commands

Global flags (placed **before** the subcommand): `--no-telemetry` disables telemetry; `--local` bypasses Daemon-First forwarding to a live `kura serve` discovered via `KURA_SERVER_URL` or loopback-only `<root>/.cache/kura-serve.json` (verified via live local PID ownership and canonical `root` / `root_sha256` on `/health`). Workspace discovery attaches `KURA_TOKEN` only when `auth_required` is true. Read-only commands fall back silently to local execution; mutating commands fail closed on missing token, HTTP `401`/`403`, or post-send failure (pass `--local` to bypass intentionally). `validate` and `maintain` run locally when `KURA_SOUL_CONFIG` is set.

| Command | Summary and main flags |
| --- | --- |
| `kura --version` | Print `kura 0.4.2`. |
| `kura init` | Create a new wiki layout. Flags: `--root DIR`, `--title TITLE`, `--json`. |
| `kura list` | List L2 pages. Flags: `--root DIR`, `--domain D`, `--kind K`, `--status S`, `--json`. |
| `kura log` | Append to `log.md`. Flags: `--verb ingest\|query\|lint`, `--summary TEXT`, `--detail LINE`, `--root DIR`, `--json`. |
| `kura search <query>` | Search L2 wiki pages. Flags: `--root DIR`, `--domain D`, `--top N`, `--min-score F`, `--mode strict\|recall`, `--active-only`, `--rebuild`, `--no-cache`, `--embed-url URL`, `--no-telemetry`, `--json`. |
| `kura read <id-or-path>` | Read one L2 page with its SHA-256. Flags: `--root DIR`, `--json`. |
| `kura write <rel-path>` | Write or update an L2 page with CAS (exits `3` on conflict). Flags: `--file PATH`, `--expected-sha256 SHA`, `--dry-run`, `--no-sync-index`, `--no-telemetry`, `--root DIR`. |
| `kura inbox <slug>` | Drop a collision-free note into `inbox/`. Flags: `--file PATH`, `--agent NAME`, `--root DIR`. |
| `kura validate` | Validate L2 pages, L1 memories, links, sources, `soul.md`, `<root>/kura.json`, and secrets. Flags: `--root DIR`, `--strict-graph` (default), `--no-strict-graph`, `--stale-days N` (default `90`), `--soul-warn-chars N`, `--soul-warn-bytes N`, `--json`. |
| `kura sync-index` | Sync SQLite metadata cache and CSR index (`--rebuild` parallelizes across up to 8 workers when corpus `>= 128` docs) and check or update `index.md`. JSON output keeps the legacy `fts5` field name for compatibility. Flags: `--root DIR`, `--rebuild`, `--no-cache`, `--optimize`, `--check-index`, `--sync-index`, `--json`. |
| `kura maintain` | Run validation, index sync, mention checks, and telemetry rollup. Flags: `--root DIR`, `--stale-days N`, `--inbox-warn-days N`, `--soul-warn-chars N`, `--soul-warn-bytes N`, `--optimize`, `--rebuild`, `--no-cache`, `--write-report`, `--lint-bundle`, `--max-bundle-bytes N`, `--json`. |
| `kura timer render` | Print or write `systemd --user` timer units. Flags: `--root DIR`, `--name SLUG`, `--bin PATH` (`%h/.local/bin/kura`), `--on-calendar SPEC` (`*-*-* 04:00:00`), `--delay SPEC` (`10m`), `--stale-days N` (`90`), `--inbox-warn-days N` (`7`), `--no-optimize`, `--out-dir DIR`. |
| `kura memory save` | Save or update an L1 memory (defaults: `--scope global`, `--kind fact`, `--origin agent`). Flags: `--root DIR`, `--id ID`, `--scope S`, `--kind K`, `--text TEXT`, `--why TEXT`, `--tags CSV`, `--wiki-target ID`, `--origin O`, `--candidate`, `--active`, `--source-agent A`, `--source-session S`, `--expected-sha256 SHA`, `--force`, `--dry-run`, `--no-telemetry`, `--json`. |
| `kura memory search <query>` | Search L1 memories. Flags: `--root DIR`, `--project P`, `--agent A`, `--kind K`, `--mode strict\|recall`, `--include-candidates`, `--include-archived`, `--all-scopes`, `--top N`, `--min-score F`, `--embed-url URL`, `--no-telemetry`, `--json`. |
| `kura memory read <id>` | Read one L1 memory record. Flags: `--root DIR`, `--json`. |
| `kura memory list` | List L1 memories. Flags: `--root DIR`, `--scope S`, `--project P`, `--agent A`, `--kind K`, `--state S`, `--include-inactive`, `--json`. |
| `kura memory forget <id>` | Soft-archive an L1 memory. Flags: `--root DIR`, `--expected-sha256 SHA`, `--no-telemetry`, `--json`. |
| `kura memory promote` | Move an L1 memory into an L2 page and shrink it to a `wiki_pointer`. Required: `--id ID`, `--wiki-path PATH`, `--file PATH`. Optional: `--root DIR`, `--summary TEXT`, `--memory-expected-sha256 SHA`, `--dry-run`, `--no-telemetry`, `--json`. |
| `kura soul <subcommand>` | Manage L0 soul config and sync (supports `--warn-chars N` and `--warn-bytes N` on `init`, `add`, `status`, `diff`, `sync`; `0` disables). Subcommands: `init`, `add`, `rm`, `enable`, `disable`, `set-budget <agent\|default> <N\|inherit> [--unit chars\|bytes]`, `status`, `diff`, `render`, `sync`, `presets`. Run `kura soul --help` for per-subcommand flags. |
| `kura embed sync` | Compute and store local `i8` embeddings via `--embed-url URL` or `--embed-gguf PATH` (or `KURA_EMBED_GGUF`). Flags: `--root DIR`, `--kind all\|mem\|doc`, `--embed-url URL`, `--embed-gguf PATH`, `--json`. |
| `kura embed local` | Run zero-HTTP pure-Blood GGUF tokenization, embedding, or latency benchmarking. Flags: `--gguf PATH` (or `KURA_EMBED_GGUF`), `--tokenize`, `--bench N`, `--threads N` (default `8`), `--stdin-json`, `--json`, `TEXT...` (manual flag parser: unknown `-*` tokens are treated as text). |
| `kura recall <query>` | Run budgeted unified L1 and L2 recall. Flags: `--root DIR`, `--project P`, `--agent A`, `--budget N`, `--mode strict\|recall`, `--embed-url URL`, `--no-telemetry`, `--json`. |
| `kura stats` | Summarize local JSONL telemetry. Flags: `--root DIR`, `--days N` (default `7`), `--json`. |
| `kura serve` | Start HTTP REST and Streamable HTTP MCP server (auto-binds `min(8, max(1, Tasks.width()))` `SO_REUSEPORT` shards on non-macOS) and publish loopback `<root>/.cache/kura-serve.json`. Defaults: `--host 127.0.0.1`, `--port 7331`, `--maintain-stale-days 90`, `--maintain-inbox-days 7`, `--soul-backrun-cooldown 600`, `--soul-backrun-timeout 120`. `--run-on-start` requires `--maintain-interval > 0`; `--soul-sync` also works standalone to opt in `POST /api/soul/sync`. Flags: `--root DIR`, `--host ADDR`, `--port PORT`, `--token TOK`, `--allow-unauthenticated`, `--maintain-interval DUR`, `--maintain-stale-days N`, `--maintain-inbox-days N`, `--no-maintain-optimize`, `--soul-sync`, `--soul-config PATH`, `--no-soul-prompt`, `--soul-backrun-cooldown DUR`, `--soul-backrun-timeout DUR`, `--embed-gguf PATH`, `--run-on-start`, `--no-telemetry`. |
| `kura bench-engine` | Internal stdin/stdout NDJSON benchmark driver over the compiled in-memory engine (used by `bench/bench_vs_engines.py`). |

## MCP server reference

- **Transports.** Streamable HTTP only (`POST /mcp` returning JSON or SSE, `202` for notifications, `DELETE /mcp` returning `204`, `GET /mcp` returning `405`, `OPTIONS /mcp` for localhost CORS) served by `kura serve`.
- **Protocol versions.** Negotiates `2024-11-05`, `2025-03-26`, `2025-06-18`, and `2025-11-25`.
- **Framing guards.** Rejects invalid UTF-8 with `-32700`, rejects batch arrays `[]` with `-32600`, caps request body size at `4 MiB` on Streamable HTTP (`POST /mcp`), and normalizes omitted or `null` tool arguments to `{}`.
- **Project filter format.** Pass `project` as `host/owner/repo` from `git remote` (for example `github.com/owner/repo`). Omit `project` for global-only recall, org or multi-repo directories, or when unsure. Only pass `dir:/abs/path` for memories saved under that path.

### Tools (16)

| Layer | Tool | Purpose |
| --- | --- | --- |
| L2 wiki | `wiki_search` | Search L2 pages with `strict` or `recall` mode, domain filter, and `active_only`. |
| L2 wiki | `wiki_read` | Read a page by `id` or relative path and return its content and `sha256`. |
| L2 wiki | `wiki_write` | Atomically create or update a page using `expected_sha256` CAS locking. |
| L2 wiki | `wiki_inbox_drop` | Write a collision-free draft into `inbox/`. |
| L2 wiki | `wiki_validate` | Validate schema, dates, active wallets, links, manifests, `soul.md`, and secrets. |
| L2 wiki | `wiki_sync_index` | Sync SQLite metadata cache and CSR index and check or regenerate `index.md` (`check_index_md`, default `true`; JSON keeps legacy `fts5` key). |
| L2 wiki | `wiki_maintain` | Run deterministic maintenance checks and optional report generation. |
| L2 wiki | `wiki_list` | List L2 pages by domain, kind, or status. |
| L2 wiki | `wiki_log_append` | Append a dated entry to `log.md`. |
| L1 memory | `memory_search` | Scoped CSR BM25+ search (with optional hybrid RRF) over L1 memories with active-state filtering and abstention. |
| L1 memory | `memory_save` | Save or update a typed L1 memory with similarity guard, byte caps, and CAS. |
| L1 memory | `memory_forget` | Soft-archive an L1 memory by `id`. |
| L1 memory | `memory_list` | List L1 memories filtered by scope, project, agent, kind, or state. |
| L1 memory | `memory_promote` | Move an L1 memory into an L2 page and leave a `wiki_pointer`. |
| Unified | `kura_recall` | Return budgeted L1 memories first, then L2 wiki hits. |
| L0 soul | `soul_propose_trim` | Submit a compressed L0 soul proposal to `.cache/soul-trim-proposal.md` with `base_sha256` CAS and secret scan (never overwrites `soul.md`). |

### Resources

| URI | Content |
| --- | --- |
| `kura://index` | Contents of `index.md`. |
| `kura://log` | Contents of `log.md`. |
| `kura://memories` | Active L1 memory catalog. |
| `kura://soul` | Always-on L0 rules from `soul.md`. |
| `kura://soul/<agent>` | Combined L0 soul for `<agent>` when `soul/<agent>.md` exists (read-only URI; not enumerated by `resources/list`). |
| `kura://page/<id>` | Markdown content for wiki page `<id>`. |

## HTTP REST API reference

All routes except `/health` and `OPTIONS /mcp` enforce bearer authentication when `KURA_TOKEN` or `--token` is configured (returning `401` with `WWW-Authenticate: Bearer`). Unauthenticated loopback mode rejects non-localhost `Host` and `Origin` headers (and `OPTIONS /mcp` without `Origin`) with HTTP `403`.

| Method | Path | Notes |
| --- | --- | --- |
| `GET` | `/health` | Unauthenticated liveness, version, `root_sha256`, `scheduler.*`, and `soul_backrun.*` status. Redacts `root`, `proposal_path`, and `last_err` when token auth is enabled. |
| `POST`, `DELETE`, `GET`, `OPTIONS` | `/mcp` | Streamable HTTP MCP endpoint with localhost CORS (`4 MiB` body cap; `406` on incompatible `Accept`). |
| `GET` | `/api/pages` | List pages (`domain`, `kind`, `status`). |
| `GET` | `/api/search` | Read-only L2 search (`q`, `domain`, `top`, `min_score`, `active_only`, `mode`). Returns `400` on missing query, invalid `mode`, `rebuild=true`, or `no_cache=true`; `500` on index error. |
| `POST` | `/api/search` | Read-only L2 lexical, pure-vector, or hybrid RRF search (`query`, `domain`, `top`, `min_score`, `active_only`, `mode`, `query_vec`, `query_vec_f32_b64`). Returns `400` on invalid input/base64/mode; `500` on index error. |
| `GET` | `/api/page` | Read one page (`target`). Returns `400` if `target` missing, `404` if not found. |
| `POST` | `/api/write` | CAS write (`path`, `content`, `expected_sha256`, `dry_run`, `sync_index`). Returns `400` bad JSON, `404` missing, `409` conflict, `422` validation failure, `500` I/O error. |
| `POST` | `/api/inbox` | Drop draft (`slug`, `content`, `agent`). |
| `POST` | `/api/log` | Append log entry (`verb`, `summary`, `details`). |
| `GET` | `/api/validate` | Run validation (`strict_graph`, `stale_days`). |
| `POST` | `/api/maintain` | Run maintenance (`stale_days`, `inbox_warn_days`, `optimize`, `rebuild`, `no_cache`). |
| `GET` | `/api/memory/list` | List L1 memories (`scope`, `project`, `agent`, `kind`, `state`, `include_inactive`). |
| `POST` | `/api/memory/search` | Search L1 memories (`query`, `project`, `agent`, `kind`, `mode`, `top=8`, `min_score=0.5/0.0`, `include_candidates`, `include_archived`, `all_scopes`, `query_vec`). Returns `400`/`500` on error. |
| `POST` | `/api/memory/save` | Create or update an L1 memory (`400` invalid/bad JSON, `409` similarity or CAS conflict, `500` I/O error). |
| `POST` | `/api/memory/forget` | Soft-archive an L1 memory (`400` on error). |
| `POST` | `/api/memory/promote` | Promote an L1 memory to an L2 page (`memory_id`, `wiki_path`, `wiki_content`, `pointer_summary`, `wiki_expected_sha256`, `memory_expected_sha256`, `dry_run`, `sync_index`; returns `warnings` on soft limit/auto-truncation; `400` on error). |
| `POST` | `/api/recall` | Budgeted unified L1 and L2 recall (`query`, `project`, `agent`, `budget_bytes=24576` or `kura.json`; `0` disables truncation, `top_memories=6`, `top_wiki=4`, `include_candidates`, `active_only_wiki`, `mode`, `query_vec`; `400`/`500` on error). When L0 exceeds budget without a matching proposal, `warnings` appends one singleflight `[kura:soul_trim_requested base_sha256=...]` hint. |
| `POST` | `/api/embed/sync` | Sync embeddings using server `--embed-gguf` / `KURA_EMBED_GGUF` or `KURA_EMBED_URL`. Rejects caller `embed_url` overrides with HTTP `400`. |
| `GET` | `/api/stats` | Return telemetry rollup (`days`). |
| `GET` | `/api/scheduler` | Return built-in maintenance and soul-sync scheduler state. |
| `GET` | `/api/soul/status` | Check configured `soul.json` targets against the server root without writing files (sanitized metadata only; omits raw diffs and local paths). |
| `POST` | `/api/soul/sync` | Sync configured `soul.json` targets matching the server root using unified budget policy. Requires `--soul-sync` (HTTP `403` otherwise); omits raw diffs and local paths. |
| `GET` | `/api/soul/proposal` | Return the latest proposal-only `.cache/soul-trim-proposal.md` (`exists`, relative `path`, `base_sha256`, `content`, `status`: `none`/`ready`/`stale`/`unknown`). |
| `POST` | `/api/soul/proposal` | Submit a compressed L0 soul proposal (`{base_sha256, content}`). Verifies `base_sha256` (409 on stale), scans for secrets (422 on hit), clears the active singleflight lease, and writes `.cache/soul-trim-proposal.md` without modifying `soul.md`. |
