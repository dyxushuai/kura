# Operations guide

These procedures cover running `kura serve` as a background daemon, configuring optional embeddings, inspecting telemetry, installing maintenance timers, and running end-to-end tests.

## Run `kura serve` with built-in maintenance

`kura serve` can run periodic maintenance and `kura soul sync` inside the server process, so you do not need a separate cron daemon.

```sh
kura serve \
	--root ~/my-wiki \
	--host 127.0.0.1 \
	--port 7331 \
	--maintain-interval 24h \
	--maintain-stale-days 90 \
	--maintain-inbox-days 7 \
	--soul-sync \
	--run-on-start
```

- Check `GET http://127.0.0.1:7331/health` or `GET http://127.0.0.1:7331/api/scheduler` to verify `runs`, `last_ok`, `last_elapsed_ms`, and `last_soul_errors`.
- Maintenance reports are written to `.cache/kura-maintenance-latest.{md,json}` and dated history is rotated under `.cache/maintenance/`.
- Sending `SIGTERM` or `SIGINT` stops the scheduler loop cleanly before exit.

## Expose `kura serve` beyond loopback

`kura serve` refuses non-loopback binds unless you configure a bearer token or explicitly opt out of authentication.

```sh
export KURA_TOKEN="$(openssl rand -hex 32)"
kura serve --root ~/my-wiki --host 0.0.0.0 --port 7331
```

Clients must send `Authorization: Bearer $KURA_TOKEN` on every `/mcp` and `/api/*` request. `/health` stays unauthenticated for liveness checks.

## Enable local hybrid vector search

Set `KURA_EMBED_URL` (and optionally `KURA_EMBED_MODEL`) on the process that runs `kura embed sync` or `kura serve`.

```sh
export KURA_EMBED_URL="http://127.0.0.1:8080/embed"
export KURA_EMBED_MODEL="all-MiniLM-L6-v2"
kura embed sync --root ~/my-wiki --kind all --json
```

When switching endpoints or models, run `kura embed sync` again. `kura` detects the changed `sha256:` space key, clears `.cache/kura-vectors.sqlite`, and re-embeds all active memories and wiki pages. Single-item writes refuse to mix incompatible spaces and leave the existing store untouched.

## Inspect telemetry and disable logging

By default, searches, recalls, and writes append JSONL events to `.cache/kura-telemetry.jsonl`. When the active file reaches `5 MB`, `kura` rotates it under lock to `.cache/kura-telemetry.jsonl.1`.

```sh
kura stats --root ~/my-wiki --days 7
kura stats --root ~/my-wiki --days 7 --json
```

To skip telemetry during tests, scripts, or benchmarks, pass `--no-telemetry` or set `KURA_NO_TELEMETRY=1`. Read-only directories skip telemetry writes silently.

## Install a standalone `systemd --user` timer

If you prefer CLI-only scheduling instead of `kura serve --maintain-interval`, install a `systemd --user` timer with `scripts/install_timer.sh`:

```sh
./scripts/install_timer.sh --root ~/my-wiki
./scripts/install_timer.sh --root ~/other-wiki --name other --on-calendar "*-*-* 05:30:00"
./scripts/install_timer.sh --name other --uninstall
```

You can inspect generated units without installing them by running `kura timer render --root ~/my-wiki`.

## Run end-to-end tests

The default suite runs against isolated temporary directories and does not touch your wiki data:

```sh
python3 scripts/run_e2e.py --bin ./kura -v
```

To verify retrieval parity against a separate wiki repository that contains `tests/retrieval_eval.json`, pass `--parity-root`:

```sh
python3 scripts/run_e2e.py --bin ./kura --parity-root /path/to/wiki -v
```

## Migrate legacy Magpie memory files

If you have existing `m_*.md` records under a Magpie memory directory, preview the migration plan with `--dry-run` before writing:

```sh
python3 scripts/migrate_magpie_memory.py --magpie-dir ~/.config/magpie/memory --wiki-root ~/my-wiki --dry-run
```
