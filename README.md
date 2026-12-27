# kura

[![CI](https://github.com/dyxushuai/kura/actions/workflows/ci.yml/badge.svg)](https://github.com/dyxushuai/kura/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![MCP: Streamable HTTP](https://img.shields.io/badge/MCP-Streamable%20HTTP-0ea5e9.svg)](docs/cli-and-api.md)
[![Blood: 0.0.25](https://img.shields.io/badge/Blood-0.0.25-334155.svg)](https://github.com/anomalyco/blood)

`kura` is a local-first Markdown knowledge base, scoped persistent memory store, and agent instruction manager (`CLAUDE.md`, `AGENTS.md`, `GEMINI.md`, Cursor `.mdc`) for AI coding agents. It compiles to one native binary written in Blood `0.0.25`, with zero external runtime dependencies and zero network capabilities in `kura_core`.

All facts stay in plain UTF-8 Markdown files under a directory you choose. Disposable WAL-backed SQLite metadata caches under `.cache/` compile into unified CSR in-memory inverted indexes (Block-Max WAND for L2), and `kura` exposes a Daemon-First CLI (`--local` fallback), a Streamable HTTP MCP server (`/mcp`), and a local REST API (`/api/*`). Optional dense vector search runs either in-process with pure-Blood GGUF BERT/XLM-R inference (`--embed-gguf` / `KURA_EMBED_GGUF`, zero network) or over HTTP (`KURA_EMBED_URL`).

```mermaid
flowchart LR
    A["Coding Agents (Claude, Codex, Cursor, +6)"] --> B["Streamable HTTP /mcp / REST /api/* / Daemon-First CLI"]
    B --> C["kura native binary (Blood 0.0.25)"]
    C --> D["L0 Soul (soul.md, 8K chars soft)"]
    C --> E["L1 Memories (memories/, 2K chars soft)"]
    C --> F["L2 Wiki (Markdown, 32K chars soft)"]
    C --> G["SQLite caches + CSR indexes + GGUF/i8 vectors (.cache/)"]
```

## Three layers of knowledge

Organize agent context by how often it is read and how large it can grow.

| Layer | Directory or files | Size limit | Purpose |
| --- | --- | --- | --- |
| L0 soul | `soul.md`, `soul/<agent>.md` | `8,192` chars soft (configurable) | Rules loaded into every session for each coding agent. |
| L1 memories | `memories/` | `2,000` chars soft (`500` ptr, `1,000` why); `16 KB` hard | Short facts, rules, preferences, and procedures scoped to global, project, or agent. |
| L2 wiki | `markets/`, `systems/`, `ops/`, `notes/` | `32,768` chars / `800` lines soft; `256 KB` hard | Full compiled reference pages linked from `index.md` and `log.md`. |

All soft budgets (CJK-fair Unicode characters) and hard DoS byte ceilings are centralized in optional `<root>/kura.json` (plus `soul.json`, env, and CLI overrides).

## Quickstart

**Install with a coding agent:** paste this prompt into Claude Code, Codex, Cursor, or any MCP-capable agent (see [Agent install guide](docs/agent-install.md) or `https://dyxushuai.github.io/kura/install.md`):

```text
Install and configure kura on this machine by following https://dyxushuai.github.io/kura/install.md
```

Or run the one-line Linux `x86_64` installer + daemon setup:

```sh
curl -fsSL https://raw.githubusercontent.com/dyxushuai/kura/main/scripts/install.sh | sh -s -- --setup --root ~/wiki
```

In five steps you will build `kura`, initialize a directory, save and recall a memory, and connect a coding agent.

1. Install `kura` (prebuilt Linux `x86_64` release or build from source with Blood `0.0.25`):

	Prebuilt Linux `x86_64`:

```sh
curl -fsSL https://raw.githubusercontent.com/dyxushuai/kura/main/scripts/install.sh | sh
```

	Pass `--version v0.5.1`, `--prefix DIR`, or `--dry-run` with `sh -s -- ...` to pin a release or inspect URLs first.

	Or build from source with Blood `0.0.25`:

```sh
export PATH="$HOME/.blood/bin:$PATH"
blood pkg fetch
blood build kura_cli.main -o ./kura
install -m 0755 ./kura ~/.local/bin/kura
```

	Verify the binary with `kura --version`. You should see `kura 0.5.1`.

2. Initialize a knowledge directory:

```sh
kura init --root ~/my-wiki --title "Engineering Wiki"
```

	`kura` creates `index.md`, `log.md`, `inbox/`, `sources/`, `.gitignore`, and domain directories (`memories/` is created on first `kura memory save`).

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

5. Connect your coding agent over Streamable HTTP (`/mcp`).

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

	Local CLI calls automatically discover the running `kura serve` instance via `<root>/.cache/kura-serve.json` (or `KURA_SERVER_URL`) after checking canonical `root` on `/health`. Pass `--local` before a subcommand to bypass the daemon.

## Sync shared agent instructions

`kura soul` renders `soul.md` (and optional per-agent overrides in `soul/<agent>.md`) into each local agent instruction file using a character-based budget policy (default `8192` Unicode chars via `<root>/kura.json` `limits.soul.warn_chars`, `soul.json` `warn_chars`, per-target `targets[].warn_chars`, `kura soul set-budget`, and `KURA_SOUL_WARN_CHARS`). Run `kura soul status --check` to detect drift. When rendered soul output exceeds budget, `kura serve` uses a `singleflight` lease (enabled by default; disable with `--no-soul-prompt`) to append one agent-agnostic compression prompt to `kura_recall` `warnings` so the calling agent can submit a proposal-only `.cache/soul-trim-proposal.md` via `soul_propose_trim` or `POST /api/soul/proposal` without spawning subprocesses or mutating `soul.md`. `POST /api/soul/sync` requires starting `kura serve` with `--soul-sync`.

```sh
kura soul presets
kura soul init --root ~/my-wiki
kura soul sync
```

## Supported coding agents

Nine presets are built in. See [Integrations guide](docs/integrations.md) for Claude Code, Codex CLI, and Cursor MCP snippets.

| Preset | Target file | Mode |
| --- | --- | --- |
| `claude` | `~/.claude/CLAUDE.md` | `fence` |
| `codex` | `~/.codex/AGENTS.md` | `fence` |
| `agy` | `~/.gemini/GEMINI.md` | `fence` |
| `pi` | `~/.pi/agent/AGENTS.md` | `fence` |
| `opencode` | `~/.config/opencode/AGENTS.md` | `fence` |
| `cursor` | `~/.cursor/rules/kura-soul.mdc` | `replace` |
| `copilot` | `~/.copilot/copilot-instructions.md` | `fence` |
| `droid` | `~/.factory/AGENTS.md` | `fence` |
| `goose` | `~/.config/goose/.goosehints` | `fence` |

## Verified benchmarks

Measured on `2026-12-26` (head-to-head, BEIR, MAB, and LongMemEval suites; pre-Wave 5 refactor) and `2026-12-27` (Tier 3 and pure-Blood GGUF Wave 5) on Linux (`--release --opt 3 --lto thin`, 0 errors) against tuned Apache Lucene 10.1.0 (JDK 21 Panama Vector SIMD + `MMapDirectory` + `forceMerge(1)` + HNSW) and LanceDB 0.42.1 (Rust/Arrow FTS + IVF-PQ + RRF). See [Benchmarks](bench/README.md) for full tables, busy-vs-idle `scale_25k` notes (`56,365 QPS` idle), `100K` IVF-Flat tradeoff (`Recall@10 = 0.2967`), and reproduction commands.

| Suite | Metric | `kura` result | Notes |
| --- | --- | --- | --- |
| NFCorpus (3,633 docs) | Lex / Vec / Hybrid `p50` | `0.017` / `0.052` / `0.119 ms` | `0.3271` / `0.3502` `nDCG@10`; `66.1 MB` RSS |
| SciFact (5,183 docs) | Lex / Vec / Hybrid `p50` | `0.116` / `0.067` / `0.305 ms` | `0.6804` / `0.7021` `nDCG@10`; `c8` vec `71,798 QPS` |
| Scale 25K (25,000 docs) | Lex / Vec / Hybrid `p50` | `0.090` / `0.211` / `0.439 ms` | Update `0.80 ms`; vec `R@10` `0.9700` (vs `0.4190` Lucene, `0.2043` LanceDB); idle `c8` lex `56,365 QPS`; `108.1 MB` RSS |
| BEIR SciFact / NFCorpus | Hybrid `nDCG@10` (HTTP) | `0.7023` / `0.3502` | `2.1 ms` / `2.2 ms` HTTP `p50` (vs `0.688` / `0.350` ref) |
| MemoryAgentBench `sh_6k` / `sh_32k` | Top-1 accuracy | `0.9900` / `0.9500` | `0` stale-fact leaks (`1.0000` with `forget_save`) |
| LongMemEval-S (500 instances) | `Recall@5` (`min_score=0.0` / default `0.5`) | `0.9104` / `0.2743` | `0.8667` abstention rate at default `0.5` |
| Tier 3 (1,000 docs, `v0.4.1`/`37a1f32`, HTTP-only) | Warm REST / HTTP MCP `p50` | `0.124` / `0.162 ms` | `sync-index` rebuild `26.391 ms`; peak RSS `17.477 MB`; 12/12 CI gates, 8-process CAS 0 corruption |
| Pure-Blood GGUF (Wave 5, `pmm-l12-i8`) | `seq=10` / `seq=70` `p50` | `4.17` / `24.48 ms` | `77/77` exact tok; avg cosine `0.997907` vs ORT; `2.63x` faster than `38687d1` at `seq=98` (`39.99 ms`) |

## How kura compares

| Approach | Source of truth | Runtime deps | Concurrent write safety | Rule sync |
| --- | --- | --- | --- | --- |
| Static prompt files | Markdown | None | Manual | Manual copy |
| `kura` | L0/L1/L2 Markdown | One native binary | `flock` + `expected_sha256` CAS | 9 built-in presets |
| Local Python/Node MCP servers | Markdown or local DB | Python or Node runtime | Usually last-write-wins | Not included |
| DB or cloud memory platforms | External DB or API | Containers or API keys | DB transactions | SDK injection |

Read the full engineering breakdown and when not to use `kura` in [How kura compares](docs/comparison.md).

## Documentation and AI context

- [Agent install guide](docs/agent-install.md): Copy-paste prompt, one-line `--setup` installer, `systemd --user` service, and MCP snippets for coding agents.
- [llms.txt](llms.txt) and [llms-full.txt](llms-full.txt): Structured index and full single-file Markdown bundle for AI agents.
- [Integrations guide](docs/integrations.md): MCP and `kura soul` setup for Claude Code, Codex CLI, Cursor, and all 9 presets.
- [How kura compares](docs/comparison.md): Tradeoffs against static prompt files, local MCP servers, and cloud memory platforms.
- [Frequently asked questions](docs/faq.md): Concise answers on setup, concurrency, abstention, privacy, and benchmarks.
- [Architecture and design](docs/architecture.md): Three-layer model, CSR in-memory indexing (Block-Max WAND), BM25+ ranking, pure-Blood GGUF inference, and vector space isolation.
- [CLI, MCP, and HTTP reference](docs/cli-and-api.md): Environment variables, every CLI flag, 16 MCP tools, `kura://` URIs, and REST routes.
- [Operations guide](docs/operations.md): Running `kura serve`, bearer auth, embeddings, telemetry, on-demand maintenance, and tests.
- [Benchmarks](bench/README.md): Public external suites and scaling and contention checks.
- [Contributing](CONTRIBUTING.md), [Security](SECURITY.md), and [CITATION.cff](CITATION.cff).

## License

MIT License. See [LICENSE](LICENSE).
