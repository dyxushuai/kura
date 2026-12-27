# Operations guide

These procedures cover running `kura serve` as a background daemon, configuring optional embeddings, inspecting telemetry, running on-demand maintenance, and running end-to-end tests.

## Run `kura serve`

`kura serve` exposes REST, Streamable HTTP MCP, and caller-driven `singleflight` recall leases in one process without a periodic background scheduler.

```sh
kura serve \
	--root ~/my-wiki \
	--host 127.0.0.1 \
	--port 7331 \
	--soul-sync
```

- On Linux, `kura serve` auto-binds `min(8, max(1, Tasks.width()))` `SO_REUSEPORT` reactor shards sharing immutable snapshots. Install prebuilt Linux `x86_64` releases via `scripts/install.sh` (`--version`, `--prefix`, `--dry-run`).
- Check `GET http://127.0.0.1:7331/health` (`root`, `root_sha256`, `soul_backrun.*`) to verify liveness and lease status.
- Run on-demand hygiene via `kura maintain --root ~/my-wiki` or `POST /api/maintain`. Maintenance reports are written to `.cache/kura-maintenance-latest.{md,json}` and dated history is rotated under `.cache/maintenance/` (retains 30 `.md` and 30 `.json` reports).
- Workspace limits across L0/L1/L2/Recall are centralized in optional `<root>/kura.json` (CJK-fair Unicode character soft warnings plus generous byte hard DoS ceilings; `0` disables any limit). L0 soul budgets use `soul.json` `warn_chars`, per-target overrides (`kura soul set-budget <agent|default> <N|inherit>`), `--warn-chars` (`kura soul`), `--soul-warn-chars` (`validate` / `maintain`), and `KURA_SOUL_WARN_CHARS`. `maintain` emits `soul_budget`, `memory_oversize`, and `wiki_oversize` action items. Unreviewed `candidate` memories expire past a 30-day read-time hard TTL (`CANDIDATE_HARD_TTL_DAYS = 30`).
- `kura serve` writes loopback `<root>/.cache/kura-serve.json` (no bearer token stored, includes `root_sha256`) on startup and removes it on shutdown only when `pid` and `url` match itself. Local CLI calls accept only loopback discovery URLs with a live same-user PID (or explicit `KURA_SERVER_URL`), attach `KURA_TOKEN` only when `auth_required` is true (or `KURA_SERVER_URL` is set), and fail closed on auth rejection for mutating commands; pass `--local` before the subcommand to bypass the daemon.
- Caller-driven `singleflight` soul compression and candidate triage prompts are enabled by default on `kura serve` (disable with `--no-soul-prompt`; tune cooldown/lease with `--soul-backrun-cooldown DUR`, default `600`, and `--soul-backrun-timeout DUR`, default `120`; accepts integer seconds or `s`/`m`/`h`/`d`). When L0 `soul.md` exceeds budget and no matching proposal exists, exactly one `kura_recall` response (`MCP` or `POST /api/recall`) includes a `[kura:soul_trim_requested base_sha256=...]` directive in `warnings`. The calling agent submits a proposal-only `.cache/soul-trim-proposal.md` via MCP `soul_propose_trim` or `POST /api/soul/proposal` (validated for `base_sha256` and scanned for secrets). Inspect via sanitized `GET /api/soul/status`, opt-in `POST /api/soul/sync` (requires `--soul-sync`), and `GET /api/soul/proposal`.
- Sending `SIGTERM` or `SIGINT` drains active connections and removes the discovery file cleanly before exit.

## Expose `kura serve` beyond loopback

`kura serve` refuses non-loopback binds unless you configure a bearer token or explicitly opt out of authentication.

```sh
export KURA_TOKEN="$(openssl rand -hex 32)"
kura serve --root ~/my-wiki --host 0.0.0.0 --port 7331
```

Clients must send `Authorization: Bearer $KURA_TOKEN` on every `/mcp` and `/api/*` request. `/health` stays unauthenticated for liveness checks.

## Enable local hybrid vector search

### Option A: Pure-Blood embedded GGUF (zero Python, zero network)

Export a quantized BERT or XLM-R GGUF v3 model once, then run `kura` directly with `--embed-gguf` or `KURA_EMBED_GGUF`:

```sh
python3 scripts/export_bert_gguf.py --model-dir /path/to/hf-model --out ~/.cache/kura-models/model-i8.gguf
kura embed local --gguf ~/.cache/kura-models/model-i8.gguf --bench 10 --json "hybrid search benchmark"
export KURA_EMBED_GGUF="$HOME/.cache/kura-models/model-i8.gguf"
kura embed sync --root ~/my-wiki --kind all --json
kura serve --root ~/my-wiki --host 127.0.0.1 --port 7331 --embed-gguf "$KURA_EMBED_GGUF"
```

### Option B: External HTTP embedding server

Set `KURA_EMBED_URL` (and optionally `KURA_EMBED_MODEL`) on the process that runs `kura embed sync` or `kura serve`.

```sh
export KURA_EMBED_URL="http://127.0.0.1:8080/embed"
export KURA_EMBED_MODEL="all-MiniLM-L6-v2"
kura embed sync --root ~/my-wiki --kind all --json
```

When switching endpoints or models, run `kura embed sync` again. `kura` detects the changed space key (`local-gguf://<name>#<sha16>` for GGUF or `sha256:` for HTTP), clears `.cache/kura-vectors.sqlite`, and re-embeds all active and candidate memories and wiki pages. Single-item writes refuse to mix incompatible spaces and leave the existing store untouched.

## Inspect telemetry and disable logging

By default, searches, recalls, and writes append JSONL events to `.cache/kura-telemetry.jsonl`. When the active file reaches `5 MB` (decimal `5,000,000` bytes), `kura` rotates it under lock to `.cache/kura-telemetry.jsonl.1`.

```sh
kura stats --root ~/my-wiki --days 7
kura stats --root ~/my-wiki --days 7 --json
```

To skip telemetry during tests, scripts, or benchmarks, pass `--no-telemetry` (before the subcommand or on supporting subcommands) or set `KURA_NO_TELEMETRY` to `1`, `true`, or `yes` (case-insensitive). Read-only directories skip telemetry writes silently.

## Run verification suites

Run the Blood unit, formal-proof (`core/formal_verify_tests.blood`), property (`core/prop_bug_tests.blood`), and native fuzz suites:

```sh
export PATH="$HOME/.blood/bin:$PATH"
blood test
blood test --fuzz 3s -k fuzz_
```

Run the end-to-end suite against isolated temporary directories:

```sh
python3 scripts/run_e2e.py --bin ./kura -v
```

To verify pure-Blood GGUF tokenizer, cosine parity, latency, and single-binary E2E against a reference Hugging Face model directory:

```sh
python3 scripts/verify_embedded_gguf.py --kura-bin ./kura --model-dir /path/to/hf-model --gguf /path/to/model-i8.gguf --wiki-dir /path/to/wiki
```

To verify retrieval parity against a separate wiki repository that contains `tests/retrieval_eval.json`, pass `--parity-root`:

```sh
python3 scripts/run_e2e.py --bin ./kura --parity-root /path/to/wiki -v
```

## Migrate legacy Magpie memory files

If you have existing `m_*.md` records under a Magpie memory directory, preview the migration plan with `--dry-run` before passing `--apply` (also supports `--kura-bin` and `--include-inferred`):

```sh
python3 scripts/migrate_magpie_memory.py --magpie-dir ~/.config/magpie/memory --wiki-root ~/my-wiki --dry-run
```
