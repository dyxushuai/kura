# CLI, MCP, and HTTP reference

This reference lists environment variables, CLI commands, MCP tools, resource URIs, and HTTP routes implemented in `kura 0.1.1`.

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
| `KURA_TOKEN` | empty | Bearer token required by `kura serve` and `kura mcp --http` when authenticating requests. |
| `KURA_NO_TELEMETRY` | unset | Set to a truthy value to disable local JSONL telemetry writes. |
| `KURA_EMBED_URL` | empty | Optional HTTP embedding endpoint (`POST` returning `{"embeddings": [[...]]}`). |
| `KURA_EMBED_MODEL` | empty | Optional model name hashed together with `KURA_EMBED_URL` into `vec_meta.space_key`. |
| `KURA_SOUL_CONFIG` | `~/.config/kura/soul.json` | Override path for the `kura soul` configuration file. |

## CLI commands

Global flag: `--no-telemetry` disables telemetry for that invocation.

| Command | Summary and main flags |
| --- | --- |
| `kura --version` | Print `kura 0.1.1`. |
| `kura init` | Create a new wiki layout. Flags: `--root DIR`, `--title TITLE`, `--json`. |
| `kura list` | List L2 pages. Flags: `--root DIR`, `--domain D`, `--kind K`, `--status S`, `--json`. |
| `kura log` | Append to `log.md`. Flags: `--verb ingest\|query\|lint`, `--summary TEXT`, `--detail LINE`, `--root DIR`, `--json`. |
| `kura search <query>` | Search L2 wiki pages. Flags: `--root DIR`, `--domain D`, `--top N`, `--min-score F`, `--mode strict\|recall`, `--active-only`, `--rebuild`, `--no-cache`, `--no-telemetry`, `--json`. |
| `kura read <id-or-path>` | Read one L2 page with its SHA-256. Flags: `--root DIR`, `--json`. |
| `kura write <rel-path>` | Write or update an L2 page with CAS. Flags: `--file PATH`, `--expected-sha256 SHA`, `--dry-run`, `--no-sync-index`, `--no-telemetry`, `--root DIR`. |
| `kura inbox <slug>` | Drop a collision-free note into `inbox/`. Flags: `--file PATH`, `--agent NAME`, `--root DIR`. |
| `kura validate` | Validate L2 pages, L1 memories, links, sources, `soul.md`, and secrets. Flags: `--root DIR`, `--strict-graph`, `--no-strict-graph`, `--stale-days N`, `--json`. |
| `kura sync-index` | Sync FTS5 index and check or update `index.md`. Flags: `--root DIR`, `--rebuild`, `--no-cache`, `--optimize`, `--check-index`, `--sync-index`, `--json`. |
| `kura maintain` | Run validation, FTS5 sync, mention checks, and telemetry rollup. Flags: `--root DIR`, `--stale-days N`, `--inbox-warn-days N`, `--optimize`, `--rebuild`, `--no-cache`, `--write-report`, `--lint-bundle`, `--max-bundle-bytes N`, `--json`. |
| `kura timer render` | Print or write `systemd --user` timer units. Flags: `--root DIR`, `--name SLUG`, `--bin PATH`, `--on-calendar SPEC`, `--delay SPEC`, `--stale-days N`, `--inbox-warn-days N`, `--no-optimize`, `--out-dir DIR`. |
| `kura memory save` | Save or update an L1 memory. Flags: `--root DIR`, `--id ID`, `--scope S`, `--kind K`, `--text TEXT`, `--why TEXT`, `--tags CSV`, `--wiki-target ID`, `--origin O`, `--candidate`, `--active`, `--source-agent A`, `--source-session S`, `--expected-sha256 SHA`, `--force`, `--dry-run`, `--no-telemetry`, `--json`. |
| `kura memory search <query>` | Search L1 memories. Flags: `--root DIR`, `--project P`, `--agent A`, `--kind K`, `--mode strict\|recall`, `--include-candidates`, `--include-archived`, `--all-scopes`, `--top N`, `--min-score F`, `--embed-url URL`, `--no-telemetry`, `--json`. |
| `kura memory read <id>` | Read one L1 memory record. Flags: `--root DIR`, `--json`. |
| `kura memory list` | List L1 memories. Flags: `--root DIR`, `--scope S`, `--project P`, `--agent A`, `--kind K`, `--state S`, `--include-inactive`, `--json`. |
| `kura memory forget <id>` | Soft-archive an L1 memory. Flags: `--root DIR`, `--expected-sha256 SHA`, `--json`. |
| `kura memory promote <id>` | Move an L1 memory into an L2 page and shrink it to a `wiki_pointer`. Flags: `--root DIR`, `--wiki-path PATH`, `--content-file PATH`, `--summary TEXT`, `--json`. |
| `kura soul <subcommand>` | Manage L0 soul config and sync. Subcommands: `init`, `add`, `rm`, `enable`, `disable`, `status`, `diff`, `render`, `sync`, `presets`. Run `kura soul --help` for per-subcommand flags. |
| `kura embed sync` | Compute and store local `i8` embeddings. Flags: `--root DIR`, `--kind all\|mem\|doc`, `--embed-url URL`, `--json`. |
| `kura recall <query>` | Run budgeted unified L1 and L2 recall. Flags: `--root DIR`, `--project P`, `--agent A`, `--budget N`, `--mode strict\|recall`, `--no-telemetry`, `--json`. |
| `kura stats` | Summarize local JSONL telemetry. Flags: `--root DIR`, `--days N`, `--json`. |
| `kura serve` | Start HTTP REST and Streamable HTTP MCP server. Flags: `--root DIR`, `--host ADDR`, `--port PORT`, `--token TOK`, `--allow-unauthenticated`, `--maintain-interval DUR`, `--maintain-stale-days N`, `--maintain-inbox-days N`, `--no-maintain-optimize`, `--soul-sync`, `--soul-config PATH`, `--run-on-start`, `--no-telemetry`. |
| `kura mcp` | Start stdio MCP server, or HTTP MCP server when `--http` is set. Accepts the HTTP flags above when `--http` is passed. |
| `kura bench-engine` | Internal stdin/stdout NDJSON benchmark driver over the compiled in-memory engine (used by `bench/bench_vs_engines.py`). |

## MCP server reference

- **Transports.** Newline-delimited JSON-RPC 2.0 over stdio (`kura mcp`), or Streamable HTTP (`POST /mcp` returning JSON or SSE, `202` for notifications, `DELETE /mcp` returning `204`, `GET /mcp` returning `405`, `OPTIONS /mcp` for localhost CORS).
- **Protocol versions.** Negotiates `2024-11-05`, `2025-03-26`, `2025-06-18`, and `2025-11-25`.
- **Framing guards.** Rejects invalid UTF-8 with `-32700`, rejects batch arrays `[]` with `-32600`, caps frame size at `16 MiB`, and normalizes omitted or `null` tool arguments to `{}`.
- **Project filter format.** Pass `project` as `host/owner/repo` from `git remote` (for example `github.com/owner/repo`). Omit `project` for global-only recall, org or multi-repo directories, or when unsure. Only pass `dir:/abs/path` for memories saved under that path.

### Tools (15)

| Layer | Tool | Purpose |
| --- | --- | --- |
| L2 wiki | `wiki_search` | Search L2 pages with `strict` or `recall` mode, domain filter, and `active_only`. |
| L2 wiki | `wiki_read` | Read a page by `id` or relative path and return its content and `sha256`. |
| L2 wiki | `wiki_write` | Atomically create or update a page using `expected_sha256` CAS locking. |
| L2 wiki | `wiki_inbox_drop` | Write a collision-free draft into `inbox/`. |
| L2 wiki | `wiki_validate` | Validate schema, dates, active wallets, links, manifests, `soul.md`, and secrets. |
| L2 wiki | `wiki_sync_index` | Sync FTS5 index and check or regenerate `index.md`. |
| L2 wiki | `wiki_maintain` | Run deterministic maintenance checks and optional report generation. |
| L2 wiki | `wiki_list` | List L2 pages by domain, kind, or status. |
| L2 wiki | `wiki_log_append` | Append a dated entry to `log.md`. |
| L1 memory | `memory_search` | Scoped FTS5 search over L1 memories with active-state filtering and abstention. |
| L1 memory | `memory_save` | Save or update a typed L1 memory with similarity guard, byte caps, and CAS. |
| L1 memory | `memory_forget` | Soft-archive an L1 memory by `id`. |
| L1 memory | `memory_list` | List L1 memories filtered by scope, project, agent, kind, or state. |
| L1 memory | `memory_promote` | Move an L1 memory into an L2 page and leave a `wiki_pointer`. |
| Unified | `kura_recall` | Return budgeted L1 memories first, then L2 wiki hits. |

### Resources

| URI | Content |
| --- | --- |
| `kura://index` | Contents of `index.md`. |
| `kura://log` | Contents of `log.md`. |
| `kura://memories` | Active L1 memory catalog. |
| `kura://soul` | Always-on L0 rules from `soul.md`. |
| `kura://soul/<agent>` | Combined L0 soul for `<agent>` when `soul/<agent>.md` exists. |
| `kura://page/<id>` | Markdown content for wiki page `<id>`. |

## HTTP REST API reference

All routes except `/health` and `OPTIONS /mcp` enforce bearer authentication when `KURA_TOKEN` or `--token` is configured. Unauthenticated loopback mode rejects non-localhost `Host` and `Origin` headers with HTTP `403`.

| Method | Path | Notes |
| --- | --- | --- |
| `GET` | `/health` | Unauthenticated liveness, version, and scheduler status. |
| `POST`, `DELETE`, `GET`, `OPTIONS` | `/mcp` | Streamable HTTP MCP endpoint with localhost CORS. |
| `GET` | `/api/pages` | List pages (`domain`, `kind`, `status`). |
| `GET` | `/api/search` | Read-only L2 search (`q`, `domain`, `top`, `min_score`, `active_only`, `mode`). Rejects `rebuild=true` and `no_cache=true` with HTTP `400`. |
| `POST` | `/api/search` | Read-only L2 lexical, pure-vector, or hybrid RRF search (`query`, `domain`, `top`, `min_score`, `active_only`, `mode`, `query_vec`, `query_vec_f32_b64`). Rejects invalid base64 or non-multiple-of-4 bytes with HTTP `400`. |
| `GET` | `/api/page` | Read one page (`target`). |
| `POST` | `/api/write` | CAS write (`path`, `content`, `expected_sha256`, `dry_run`, `sync_index`). Returns `409` on conflict. |
| `POST` | `/api/inbox` | Drop draft (`slug`, `content`, `agent`). |
| `POST` | `/api/log` | Append log entry (`verb`, `summary`, `details`). |
| `GET` | `/api/validate` | Run validation (`strict_graph`, `stale_days`). |
| `POST` | `/api/maintain` | Run maintenance (`stale_days`, `inbox_warn_days`, `optimize`, `rebuild`, `no_cache`). |
| `GET` | `/api/memory/list` | List L1 memories (`scope`, `project`, `agent`, `kind`, `state`, `include_inactive`). |
| `POST` | `/api/memory/search` | Search L1 memories (JSON body). |
| `POST` | `/api/memory/save` | Create or update an L1 memory (returns `409` on similarity or CAS conflict). |
| `POST` | `/api/memory/forget` | Soft-archive an L1 memory. |
| `POST` | `/api/memory/promote` | Promote an L1 memory to an L2 page. |
| `POST` | `/api/recall` | Budgeted unified L1 and L2 recall. |
| `POST` | `/api/embed/sync` | Sync embeddings using server `KURA_EMBED_URL`. Rejects caller `embed_url` overrides with HTTP `400`. |
| `GET` | `/api/stats` | Return telemetry rollup (`days`). |
| `GET` | `/api/scheduler` | Return built-in maintenance and soul-sync scheduler state. |
