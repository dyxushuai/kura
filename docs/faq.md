# Frequently asked questions

These concise answers explain what `kura` does, how it runs locally, and how it fits into multi-agent coding workflows.

## What is kura?

`kura` is a local-first Markdown knowledge base, scoped persistent memory store, and agent instruction manager for AI coding agents. It compiles to one native binary written in Blood `0.0.25` with zero external runtime dependencies. Every fact stays in plain UTF-8 Markdown on disk across three layers (L0 soul, L1 memories, and L2 wiki), while disposable SQLite metadata caches (compiled into unified CSR in-memory indexes) live under `.cache/`. It exposes a Daemon-First CLI (`--local` fallback), a Streamable HTTP MCP server (`/mcp`), and a local REST API (`/api/*`).

## How do I share persistent memory across Claude Code, Codex, and Cursor?

Start one `kura serve --root ~/my-wiki --host 127.0.0.1 --port 7331` process and point each client at `http://127.0.0.1:7331/mcp`. All connected agents share the same `memories/` store, wiki pages, and immutable read snapshots over Streamable HTTP. Save scoped rules with `memory_save` using `global`, `project:<host/owner/repo>`, or `agent:<name>`, and fetch budgeted context with `kura_recall`. See the [Integrations guide](integrations.md) for client configuration snippets.

## How does kura sync CLAUDE.md, AGENTS.md, and Cursor rules?

`kura soul` renders a single `soul.md` file (plus optional per-agent overrides in `soul/<agent>.md`) into each coding agent instruction file. Nine presets are built in: `claude`, `codex`, `agy`, `pi`, `opencode`, `cursor`, `copilot`, `droid`, and `goose`. In `fence` mode, `kura soul sync` updates only the lines between managed markers so local notes stay intact. In `replace` mode, used by Cursor `.mdc` rules, it writes YAML frontmatter followed by the rendered body. Run `kura soul status --check` to detect drift.

## Does kura require Docker, Python, Node.js, or an external vector database?

No. The `kura` runtime is a single native binary with WAL-backed SQLite metadata storage, in-memory CSR indexing, and zero external runtime services. Docker, Python, Node.js, and external vector databases are not required for lexical search, memory storage, wiki validation, soul sync, MCP serving, or offline pure-Blood GGUF BERT/XLM-R vector search (`--embed-gguf` / `KURA_EMBED_GGUF` / `kura embed local`). Python is used only for optional repository tests, benchmarks, GGUF export/verification helpers (`scripts/export_bert_gguf.py`, `scripts/verify_embedded_gguf.py`), and the legacy migration helper script. Optional remote dense vector fusion activates if you set `KURA_EMBED_URL` to your own HTTP embedding server.

## How does kura prevent concurrent AI agents from corrupting Markdown files?

Every mutating write acquires an exclusive advisory `flock` on `.cache/kura-write.lock` or `.cache/kura-memory.lock` opened with `O_NOFOLLOW`. Updates to existing wiki pages and memories require `expected_sha256` compare-and-swap locking. If another agent changed the file first, `kura` leaves disk untouched, returns HTTP `409` or a conflict result, and includes a unified diff so the caller can merge cleanly. Draft drops through `wiki_inbox_drop` create collision-free filenames.

## What is the difference between strict mode and recall mode?

`strict` mode is the default for `kura search`, `kura memory search`, and `kura_recall`. It applies concept-coverage gates and drops weak partial matches so unrelated pages do not enter an agent prompt. `recall` mode disables the strict cutoff and returns low-confidence candidates for exploration or debugging. Both modes use the same WAL-backed SQLite metadata store, in-memory CSR index, table-driven Porter1 English stemming, CJK bigrams, and BM25+ scoring. See [Architecture and design](architecture.md) for ranking details.

## Why does kura use Streamable HTTP MCP only?

`kura serve` unifies MCP (`/mcp`), REST (`/api/*`), Daemon-First CLI calls, periodic maintenance, and optional `singleflight` soul trim proposals in one process. Multiple coding agents, subagents, and CLI invocations share immutable in-memory read snapshots, serialized writes, and consistent L0 soul budget policy without duplicate caches or cross-process lock races. Pass `--local` before a CLI subcommand when you need offline direct execution.

## How does kura handle oversized L0 soul files?

When rendered soul output exceeds the configured budget (default `8192` Unicode chars via `<root>/kura.json` `limits.soul.warn_chars`, `soul.json` `warn_chars` / legacy `warn_bytes`, per-target overrides, `KURA_SOUL_WARN_CHARS` / `KURA_SOUL_WARN_BYTES`, or `kura soul set-budget`), `validate`, `maintain`, and `soul status` report unified warnings (`maintain` emits `soul_budget` action items). By default on `kura serve` (disable with `--no-soul-prompt`), a `singleflight` lease attaches one agent-agnostic `[kura:soul_trim_requested base_sha256=...]` prompt to `kura_recall` `warnings` without spawning subprocesses. The calling agent submits a proposal-only `.cache/soul-trim-proposal.md` via MCP `soul_propose_trim` or `POST /api/soul/proposal` (validated for `base_sha256` and scanned for secrets) without mutating `soul.md`. `POST /api/soul/sync` requires `--soul-sync`.

## Can I edit kura files in Obsidian or VS Code and track them in Git?

Yes. Plain Markdown files are the sole source of truth. You can open `~/my-wiki` in Obsidian, VS Code, or any text editor, commit changes to Git, and review diffs directly. Standard Markdown links and wikilinks connect L2 pages. On the next query, `kura` checks file metadata (`mtime_ns`, `ctime_ns`, `inode`, and `size_bytes`) and incrementally updates only changed entries under `.cache/`. Deleting `.cache/` is safe because `kura` rebuilds it from disk.

## How does kura prevent secrets from leaking into memories or wiki pages?

`kura` scans text before writing wiki pages, memories, and soul files, and blocks writes that match credential patterns. Detection covers GitHub tokens, OpenAI project, service, and legacy `sk-` keys, Anthropic keys, Google API keys, AWS keys, Slack tokens, PEM private keys, EVM private key assignments, and `Authorization: Bearer` headers. Local telemetry redacts matching values as `[redacted]` before writing `.cache/kura-telemetry.jsonl`. See [Security policy](../SECURITY.md) for full network and filesystem boundaries.

## How can I reproduce kura benchmarks?

Build `./kura` and run the scripts in `bench/`. Head-to-head comparison against Apache Lucene 10.1.0 and LanceDB 0.42.1 runs via `bench/bench_vs_engines.py`. Pure-Blood GGUF inference parity and latency run via `scripts/verify_embedded_gguf.py` and `kura embed local --bench N`. Tier 2 runs public external suites: BEIR (`SciFact` and `NFCorpus`), LongMemEval-S (500 instances), and MemoryAgentBench (`factconsolidation_sh_6k` and `factconsolidation_sh_32k`). Tier 3 (`bench/perf.py`) measures warm HTTP `serve`, Streamable HTTP `/mcp`, cold CLI latency, incremental sync, cold rebuild, peak RSS, and 8-process compare-and-swap races across synthetic corpora. See [Benchmarks](../bench/README.md) for exact commands and latest measured results.
