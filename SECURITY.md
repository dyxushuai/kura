# Security policy

This document describes how `kura` isolates local data, protects HTTP endpoints, and handles vulnerability reports.

## Network and HTTP boundaries

- `kura serve` binds to `127.0.0.1:7331` by default and writes `<root>/.cache/kura-serve.json` (`pid`, `url`, `root`, `auth_required`) without storing bearer tokens so local CLI invocations can discover it safely.
- Non-loopback binds refuse to start unless you pass `--token` (or set `KURA_TOKEN`) or explicitly pass `--allow-unauthenticated`.
- Bearer token comparison uses constant-time equality (`std.crypto.ct_eq`).
- Unauthenticated loopback mode accepts only localhost `Host` and `Origin` headers (`localhost`, `127.0.0.1`, and `[::1]`) and returns HTTP `403` for other values.
- CORS headers apply only to `/mcp` routes for allowed localhost origins. REST routes under `/api/*` do not emit CORS headers.
- `GET /api/search` is read-only. Requests that pass `rebuild=true` or `no_cache=true` receive HTTP `400` and are directed to `POST /api/maintain`.
- `POST /api/embed/sync` rejects caller-supplied `embed_url` overrides over HTTP to prevent server-side request forgery. Configure `KURA_EMBED_URL` or zero-network `KURA_EMBED_GGUF` / `--embed-gguf` on the server process instead.
- `KURA_EMBED_URL` allows loopback and private-network HTTP endpoints so local embedding servers work without extra flags. Set `KURA_EMBED_URL` only in trusted server environments.
- `GET /health` is unauthenticated and reports version and scheduler counters. Restrict network exposure or place a reverse proxy in front when binding beyond `127.0.0.1`.

## Filesystem and data boundaries

- `kura` targets single-user local workspaces. Advisory lock files (`.cache/kura-write.lock`, `.cache/kura-memory.lock`, and `.cache/kura-telemetry.lock`) open with `O_NOFOLLOW`.
- Reads and writes reject symlinks, dotfiles, path-traversal segments, and disallowed extensions across wiki, memory, soul, and cache directories.
- `<root>/kura.json` is operator-managed and not writable via `wiki_write`; `load_kura_limits` rejects symlinks, non-regular files, and configs exceeding `64 KiB`.
- `kura soul` configs, `kura soul` targets, and `kura timer render --out-dir` verify both ancestor directories and leaf paths before reading, writing, or deleting. Local multi-user TOCTOU races between `lstat` and `open` on regular files are outside the single-user threat model.
- `kura_core` declares no network capabilities (`caps: [.Clock, .Fs, .Stdio]`; `test_caps` adds `.Env`). Optional HTTP embedding requests live only in `kura_cli`. The `diff` package is the sole `allow_ffi: true` dependency in `kura_core` (restricted to an explicit callback allowlist).
- Optional in-service soul compression backrun (`--soul-backrun-cmd` or `soul.json` `backrun`) isolates stdin from caller queries and telemetry, scans generated proposals for secrets before writing `.cache/soul-trim-proposal.md` with `base_sha256`, enforces cooldown with exponential backoff and `SIGTERM` timeouts, and never mutates `soul.md` or `soul/*.md`.
- Local GGUF model files passed via `--embed-gguf` or `KURA_EMBED_GGUF` are parsed in pure Blood without network access (`core/embed_gguf.blood`) and fuzzed by `fuzz_gguf_parser` (`core/prop_bug_tests.blood`).
- Secret scanning runs before writing wiki pages, memories, and soul files. Detected literals block the write. Patterns cover GitHub tokens, OpenAI project, service, and legacy `sk-` keys, Anthropic keys, Google API keys, AWS keys, Slack tokens, PEM private keys, EVM private key assignments, and `Authorization: Bearer` headers.
- Telemetry previews and scope strings run through secret scanning before writing `.cache/kura-telemetry.jsonl`. Matching values are stored as `[redacted]`.
- Vector metadata in `.cache/kura-vectors.sqlite` stores a `sha256:` digest of the embedding endpoint and model identifier instead of the raw URL.

## Supported versions

Security fixes land on the `main` branch and are shipped in tagged GitHub releases (currently `v0.2.0`) built by `.github/workflows/release.yml` and installed via `scripts/install.sh`. Build from the latest commit on `main` or upgrade to the latest release tag when updating an installation.

## Reporting a vulnerability

Do not open a public GitHub issue for security bugs or exploit reproductions.

Report vulnerabilities privately through GitHub Security Advisories on this repository. Include the commit hash, the minimal command or HTTP request that reproduces the issue, and the affected component. We will acknowledge receipt and coordinate a fix before public disclosure.
