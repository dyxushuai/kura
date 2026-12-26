# Contributing to kura

Follow these steps to set up a development checkout, verify changes, and submit pull requests.

## Prerequisites

- Blood `0.0.23` installed under `$HOME/.blood/bin/blood`.
- Python `3.12` or newer for end-to-end tests, invariant checks, and benchmarks.

## Run local checks

Run every check below before opening a pull request. CI runs the same commands.

```sh
export PATH="$HOME/.blood/bin:$PATH"
blood pkg fetch
blood check --all-errors
blood lint core/ app/
python3 scripts/check_repo_invariants.py
blood test
blood build kura_cli.main -o ./kura
python3 scripts/run_e2e.py --bin ./kura -v
KURA_NO_TELEMETRY=1 python3 bench/perf.py --bin ./kura --scales 100,1000
```

## Coding rules

- Keep every `.blood` and `.py` file at or below 500 lines.
- Keep `core/` and `app/` at zero `blood lint` findings.
- Keep `kura_core` free of network calls and environment access. Put CLI, HTTP, and embedding client code in `app/`.
- Use synthetic test fixtures only. Do not commit personal knowledge base data, real credentials, or hardcoded user home paths.
- Use straight ASCII punctuation in Markdown and comments. Do not add em dashes or en dashes.
- Write Conventional Commit subjects in imperative English at 72 characters or fewer, for example `fix(vector): reject unkeyed legacy store`.

See [AGENTS.md](AGENTS.md) for the full rule and enforcement table.

## Submit a pull request

1. Create a focused branch from `main`.
2. Make the smallest change that solves the issue and add tests that fail on the old behavior.
3. Run the local check sequence above and confirm every command exits `0`.
4. Describe why the change is needed, how it works, and which commands you ran in the pull request body.
