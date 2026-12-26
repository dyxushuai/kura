# kura

`kura` is a local Markdown knowledge base, scoped memory store, and agent instruction manager for AI coding agents. It compiles to one native binary written in pure Blood (`0.0.23`), with zero C FFI in the engine and zero runtime dependencies.

It ships a CLI, a stdio MCP server, a Streamable HTTP MCP server, and a local REST API. All data stays in plain Markdown files on disk under a directory you choose, while SQLite FTS5 indexes and local caches live under `.cache/`.

## Three layers of knowledge

Organize agent context by how often it needs to be read and how large it can grow.

| Layer | Directory or files | Size limit | Purpose |
| --- | --- | --- | --- |
| L0 soul | `soul.md`, `soul/<agent>.md` | 4 KB per agent | Rules loaded into every session for each coding agent. |
| L1 memories | `memories/` | 800 B (`240 B` for `wiki_pointer`) | Short facts, rules, preferences, and procedures scoped to global, project, or agent. |
| L2 wiki | `markets/`, `systems/`, `ops/`, `notes/` | 350 lines and 16 KB per page | Full compiled reference pages linked from `index.md` and `log.md`. |

## Quickstart

In five steps you will build `kura`, initialize a directory, save and recall a memory, and connect a coding agent.

1. Build and install `kura` with Blood `0.0.23`:

```sh
export PATH="$HOME/.blood/bin:$PATH"
blood pkg fetch
blood build kura_cli.main -o ./kura
install -m 0755 ./kura ~/.local/bin/kura
```

	Verify the binary with `kura --version`. You should see `kura 0.1.0`.

2. Initialize a knowledge directory:

```sh
kura init --root ~/my-wiki --title "Engineering Wiki"
```

	`kura` creates `index.md`, `log.md`, `inbox/`, `sources/`, `memories/`, and domain directories.

3. Save an L1 memory and recall it:

```sh
kura memory save --root ~/my-wiki --scope global --kind rule --text "Run unit tests before opening a pull request."
kura recall "pull request tests" --root ~/my-wiki --budget 4096 --json
```

	The JSON output sets `"ok": true` and lists the saved memory under `"memories"`.

4. Start the local HTTP and MCP server:

```sh
kura serve --root ~/my-wiki --host 127.0.0.1 --port 7331
```

	In another terminal, check `http://127.0.0.1:7331/health`. You should receive JSON with `"ok": true` and `"service": "kura"`.

5. Connect your coding agent over Streamable HTTP or stdio.

	For a Streamable HTTP client such as Claude Code or Codex, point the client at `http://127.0.0.1:7331/mcp`:

```json
{
	"mcpServers": {
		"wiki": {
			"type": "http",
			"url": "http://127.0.0.1:7331/mcp"
		}
	}
}
```

	If you prefer stdio without a background daemon, run `kura mcp --root ~/my-wiki` directly:

```json
{
	"mcpServers": {
		"wiki": {
			"command": "kura",
			"args": ["mcp", "--root", "~/my-wiki"]
		}
	}
}
```

## Sync shared agent instructions

`kura soul` renders `soul.md` (and optional per-agent overrides in `soul/<agent>.md`) into each local agent instruction file. Nine presets are built in: `claude`, `codex`, `agy`, `pi`, `opencode`, `cursor`, `copilot`, `droid`, and `goose`.

```sh
kura soul presets
kura soul init --root ~/my-wiki
kura soul sync
```

`kura soul sync` writes between managed markers in `fence` mode (or replaces the whole file in `replace` mode, as used for Cursor rules). Run `kura soul status --check` to detect drift.

## What else is included

- **Safe atomic writes.** `wiki_write` uses `expected_sha256` compare-and-swap locking under an advisory `flock`, rejects secrets and symlinks, and returns a unified diff on conflict.
- **Fast local search.** Incremental WAL-backed SQLite FTS5 indexes support English stemming, CJK bigrams, BM25+ scoring, strict abstention, and optional local vector fusion via `KURA_EMBED_URL`.
- **15 MCP tools and resources.** Expose L1 memory, L2 wiki, `kura_recall`, and `kura://` resources over stdio or Streamable HTTP.
- **Built-in scheduler.** `kura serve` can run periodic maintenance and `kura soul sync` without an external cron daemon.
- **Local observability.** Optional JSONL telemetry under `.cache/kura-telemetry.jsonl` summarizes call counts, latency percentiles, zero-hit queries, and write conflicts via `kura stats`.

## Documentation

- [Architecture and design](docs/architecture.md): Why the three-layer model exists, how search and ranking work, and how concurrency and safety are enforced.
- [CLI, MCP, and HTTP reference](docs/cli-and-api.md): Environment variables, every CLI command, the 15 MCP tools, resource URIs, and REST endpoints.
- [Operations guide](docs/operations.md): Running `kura serve` in the background, bearer auth, vector embeddings, telemetry, timers, and tests.
- [Benchmarks](bench/README.md): Public external suites (BEIR, LongMemEval-S, MemoryAgentBench) and scaling and contention checks.
- [Contributing](CONTRIBUTING.md): Prerequisites, local checks, and pull request workflow.
- [Security](SECURITY.md): Network boundaries, filesystem isolation, and vulnerability reporting.

## License

MIT License. See [LICENSE](LICENSE).
