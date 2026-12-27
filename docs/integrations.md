# Integrations guide

This guide shows how to connect `kura` to local AI coding agents over MCP and how to sync shared instruction files with `kura soul`.

## Single Streamable HTTP transport (`kura serve`)

All MCP clients connect to **Streamable HTTP (`kura serve` on `/mcp`)**. One server process shares immutable read snapshots across concurrent callers, serializes writes with `flock` and `expected_sha256`, accepts Daemon-First CLI forwarding (via `<root>/.cache/kura-serve.json` or `KURA_SERVER_URL`, bypassed with `--local`), optionally runs zero-Python pure-Blood GGUF hybrid search with `--embed-gguf` / `KURA_EMBED_GGUF`, and runs periodic maintenance, `kura soul sync`, and optional `singleflight` soul trim proposals.

## Claude Code

Point Claude Code at a running `kura serve` instance over Streamable HTTP:

```sh
claude mcp add --transport http wiki http://127.0.0.1:7331/mcp
```

To manage `~/.claude/CLAUDE.md` from `soul.md` and optional `soul/claude.md`, run `kura soul init --root ~/my-wiki` and `kura soul sync`. `kura` updates only the managed marker block and keeps any surrounding local notes untouched.

## Codex CLI

Add a Streamable HTTP server entry to `~/.codex/config.toml`:

```toml
[mcp_servers.wiki]
url = "http://127.0.0.1:7331/mcp"
```

When you run `kura soul sync`, `kura` writes the managed block into `~/.codex/AGENTS.md` in `fence` mode.

## Cursor

Add the local HTTP server to `~/.cursor/mcp.json`:

```json
{
	"mcpServers": {
		"wiki": {
			"url": "http://127.0.0.1:7331/mcp"
		}
	}
}
```

For shared rules, the `cursor` preset writes `~/.cursor/rules/kura-soul.mdc` in `replace` mode with this YAML frontmatter:

```yaml
---
description: Kura L0 soul rules
alwaysApply: true
---
```

## Built-in `kura soul` presets

Run `kura soul presets` to list all nine built-in targets relative to `$HOME`:

| Agent preset | Target file | Mode |
| --- | --- | --- |
| `claude` | `~/.claude/CLAUDE.md` | `fence` |
| `codex` | `~/.codex/AGENTS.md` | `fence` |
| `agy` | `~/.gemini/GEMINI.md` | `fence` |
| `pi` | `~/.pi/agent/AGENTS.md` | `fence` |
| `opencode` | `~/.config/opencode/AGENTS.md` | `fence` |
| `cursor` | `~/.cursor/rules/kura-soul.mdc` | `replace` (with frontmatter) |
| `copilot` | `~/.copilot/copilot-instructions.md` | `fence` |
| `droid` | `~/.factory/AGENTS.md` | `fence` |
| `goose` | `~/.config/goose/.goosehints` | `fence` |

Add custom targets with `kura soul add <agent> [path] --mode fence|replace` (also supports `--frontmatter`, `--warn-chars N`, `--warn-bytes N`, and `--enabled`/`--disabled`; omitting flags on an existing target preserves its stored fields). Configure the soft L0 size warning in `<root>/kura.json` (`limits.soul.warn_chars`, default `8192`, `0` disables), in `soul.json` (`warn_chars`/`warn_bytes` or per-target overrides via `kura soul set-budget <agent|default> <N|inherit> [--unit chars|bytes]`), or at runtime with `--warn-chars N` / `--warn-bytes N` / `KURA_SOUL_WARN_CHARS` / `KURA_SOUL_WARN_BYTES`. Run `kura soul status --check` to detect drift in CI or local scripts. It exits `0` when all enabled targets match `soul.md` and `1` on drift or errors.

## Scoping tip for multi-repo workspaces

Pass `project` to `kura_recall` and `memory_search` as `host/owner/repo` from `git remote` (for example `github.com/owner/repo`). Omit `project` when working across multiple repositories or when you want only `global` memories. See [CLI, MCP, and HTTP reference](cli-and-api.md) for all 16 tools and resource URIs.
