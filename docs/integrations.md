# Integrations guide

This guide shows how to connect `kura` to local AI coding agents over MCP and how to sync shared instruction files with `kura soul`.

## Choose Streamable HTTP or stdio

Use **Streamable HTTP (`kura serve`)** when several coding agent windows or subagents run at the same time. One server process shares immutable read snapshots across concurrent callers, serializes writes with `flock` and `expected_sha256`, optionally runs zero-Python pure-Blood GGUF hybrid search with `--embed-gguf` / `KURA_EMBED_GGUF`, and runs periodic maintenance and `kura soul sync` when enabled with `--maintain-interval` and `--soul-sync`.

Use **stdio (`kura mcp`)** for a single local session when you do not want a background daemon.

## Claude Code

Point Claude Code at a running `kura serve` instance over Streamable HTTP:

```sh
claude mcp add --transport http wiki http://127.0.0.1:7331/mcp
```

Or add the stdio entry to your MCP configuration file:

```json
{
	"mcpServers": {
		"wiki": {
			"command": "kura",
			"args": ["mcp", "--root", "/path/to/my-wiki"]
		}
	}
}
```

To manage `~/.claude/CLAUDE.md` from `soul.md` and optional `soul/claude.md`, run `kura soul init --root ~/my-wiki` and `kura soul sync`. `kura` updates only the managed marker block and keeps any surrounding local notes untouched.

## Codex CLI

Add a Streamable HTTP server entry to `~/.codex/config.toml`:

```toml
[mcp_servers.wiki]
url = "http://127.0.0.1:7331/mcp"
```

If you prefer stdio without `kura serve`:

```toml
[mcp_servers.wiki]
command = "kura"
args = ["mcp", "--root", "/path/to/my-wiki"]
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

Add custom targets with `kura soul add <agent> [path] --mode fence|replace` (also supports `--frontmatter`, `--warn-bytes N`, and `--disabled`). Configure the soft L0 size warning globally with `soul.json` `warn_bytes` (default `4096`, `0` disables), per target with `targets[].warn_bytes`, or at runtime with `--warn-bytes N` / `KURA_SOUL_WARN_BYTES`. Run `kura soul status --check` to detect drift in CI or local scripts. It exits `0` when all enabled targets match `soul.md` and `1` on drift or errors.

## Scoping tip for multi-repo workspaces

Pass `project` to `kura_recall` and `memory_search` as `host/owner/repo` from `git remote` (for example `github.com/owner/repo`). Omit `project` when working across multiple repositories or when you want only `global` memories. See [CLI, MCP, and HTTP reference](cli-and-api.md) for all 15 tools and resource URIs.
