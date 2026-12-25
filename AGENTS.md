# Repository instructions

`kura` is the standalone pure-Blood (`0.0.23`) dual-tier L1 memory (`memories/` + `.cache/kura-memory.sqlite`) and L2 Markdown wiki engine with stdio MCP (15 tools), Streamable HTTP MCP, and a REST JSON API. It must remain completely decoupled from any personal knowledge base data.

## Hard rules

- Never commit personal wiki data, trader handles, wallet research, or secrets. Use synthetic fixtures only.
- Keep every `.blood` and `.py` source file strictly at or below 500 lines.
- Keep `kura_core` and `kura_cli` at zero `blood lint` findings (upstream `bsqlite` advisories are external).
- Write docs, code comments, and Conventional Commit subjects in concise English (no em dashes or en dashes).
- Prefix Blood commands with `export PATH="$HOME/.blood/bin:$PATH"`.

## Verification

```sh
export PATH="$HOME/.blood/bin:$PATH"
blood check --all-errors
blood lint core/ app/
blood test
blood build kura_cli.main -o ./kura
python3 scripts/run_e2e.py -v
```
