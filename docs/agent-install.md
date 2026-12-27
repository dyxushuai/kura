# Agent install guide

Copy-paste prompt for any AI coding agent (Claude Code, Codex, Cursor, Antigravity, Pi, OpenCode, Droid, Goose):

```text
Install and configure kura on this machine by following https://dyxushuai.github.io/kura/install.md
```

One-line installer and local daemon setup (Linux `x86_64`):

```sh
curl -fsSL https://raw.githubusercontent.com/dyxushuai/kura/main/scripts/install.sh | sh -s -- --setup --root ~/wiki
```

Pass `--version vX.Y.Z`, `--prefix DIR`, `--port PORT`, `--no-service`, or `--dry-run` with `sh -s -- ...` to pin a version or inspect actions before changing disk.

## Deterministic agent playbook

Follow these six steps in order. Do not overwrite existing MCP server configs or `soul.md` blindly.

### 1. Install the binary

On Linux `x86_64`, download the checksum-verified release binary into `~/.local/bin/kura`:

```sh
curl -fsSL https://raw.githubusercontent.com/dyxushuai/kura/main/scripts/install.sh | sh
```

On macOS or ARM64, build from source with Blood `0.0.25`:

```sh
git clone https://github.com/dyxushuai/kura.git && cd kura
export PATH="$HOME/.blood/bin:$PATH"
blood pkg fetch
blood build kura_cli.main --release --opt 3 --lto thin -o ./kura
install -m 0755 ./kura ~/.local/bin/kura
```

Verify installation:

```sh
~/.local/bin/kura --version
```

### 2. Initialize the workspace

Pick one root directory (default `~/wiki`). `kura init` is idempotent and preserves existing files:

```sh
KURA_ROOT="${KURA_ROOT:-$HOME/wiki}"
~/.local/bin/kura init --root "$KURA_ROOT" --title "Knowledge Base"
```

### 3. Start the persistent HTTP/MCP daemon

On Linux with `systemd --user`, create `~/.config/systemd/user/kura-serve.service` (skip overwriting if it already exists, and restart it if active):

```ini
[Unit]
Description=Kura local HTTP/MCP server and scheduler
After=network.target

[Service]
Type=simple
WorkingDirectory=<ABSOLUTE_ROOT>
ExecStart=<ABSOLUTE_BIN> serve --root <ABSOLUTE_ROOT> --host 127.0.0.1 --port 7331 --maintain-interval 4h --maintain-stale-days 90 --maintain-inbox-days 7 --soul-sync --run-on-start
Restart=on-failure
RestartSec=2

[Install]
WantedBy=default.target
```

Enable and start the unit:

```sh
systemctl --user daemon-reload
systemctl --user enable --now kura-serve.service
```

On macOS or containers without `systemd --user`, start `kura serve` directly in the background:

```sh
nohup ~/.local/bin/kura serve --root "$KURA_ROOT" --host 127.0.0.1 --port 7331 --maintain-interval 4h --soul-sync --run-on-start >/tmp/kura-serve.log 2>&1 &
```

Verify liveness:

```sh
curl -fsS http://127.0.0.1:7331/health
```

Confirm `"ok":true` and `"service":"kura"`.

### 4. Connect MCP (`/mcp`) per agent

Configure each detected coding agent to connect over Streamable HTTP to `http://127.0.0.1:7331/mcp` (merge cleanly into existing configs instead of replacing them):

- **Claude Code**:

```sh
claude mcp add --transport http --scope user wiki http://127.0.0.1:7331/mcp
```

- **Codex CLI** (`~/.codex/config.toml`):

```toml
[mcp_servers.wiki]
url = "http://127.0.0.1:7331/mcp"
```

- **Cursor** (`~/.cursor/mcp.json`):

```json
{
	"mcpServers": {
		"wiki": {
			"url": "http://127.0.0.1:7331/mcp"
		}
	}
}
```

- **Antigravity, Gemini CLI, OpenCode, Pi, Droid, Goose**: add an MCP server named `wiki` using Streamable HTTP (`type: "http"`, `url: "http://127.0.0.1:7331/mcp"`).

### 5. Optional: sync L0 `soul.md`

If `<ROOT>/soul.md` exists and the user wants shared instructions synced across local agents:

```sh
~/.local/bin/kura soul init --root "$KURA_ROOT"
~/.local/bin/kura soul sync
```

When rendered soul output exceeds budget (default `8192` Unicode chars), `kura serve` issues a singleflight `[kura:soul_trim_requested base_sha256=...]` hint in `kura_recall` `warnings` so one calling agent can submit a proposal-only `.cache/soul-trim-proposal.md` via `soul_propose_trim` (never overwriting `soul.md`).

### 6. Verify and report

Run these read-only checks and report their results to the user:

```sh
~/.local/bin/kura --version
curl -fsS http://127.0.0.1:7331/health
~/.local/bin/kura validate --root "$KURA_ROOT" --strict-graph
~/.local/bin/kura memory save --root "$KURA_ROOT" --dry-run --text "Install check"
~/.local/bin/kura recall "install" --root "$KURA_ROOT" --json
```

## Safety guardrails

- Never bind `kura serve` to a non-loopback address without `--token` (or `KURA_TOKEN`).
- Never store API keys, tokens, private keys, or personal credentials in `soul.md`, `memories/`, or wiki pages.
- Never overwrite existing user MCP entries or an existing `kura-serve.service` without confirmation.
- On upgrades, replace `~/.local/bin/kura` atomically (`install` to `.new` then `mv -f`) to avoid `ETXTBSY`.
