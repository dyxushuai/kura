# Editorial Policy and Content Gates

This document defines the surface-tiered editorial contract, deterministic CI gates, and reusable author/reviewer prompts for `kura`.

## 1. Surface-tier contract

| Surface | Paths | Reader goal | Required | Excluded (move to Reference) |
| --- | --- | --- | --- | --- |
| **Landing** | `site/index.html` | What does it do for me? | Outcome, one credible number, next action | Commit hashes, Wave tags, CI gate counts, CPU/governor/sampling dumps |
| **Overview** | `README.md` | Should I adopt it and how? | Architecture summary, quickstart, headline benchmarks, links | Commit hashes, inline config-key dumps, multi-condition benchmark paragraphs |
| **Reference** | `bench/README.md`, `docs/` | How do I verify or configure? | Exact flags, full methodology, tradeoffs, reproduction steps | Marketing slogans |
| **Machine** | `llms.txt`, `llms-full.txt`, `site/llms*.txt` | What are the canonical facts? | Generated via `scripts/build_llms_txt.py --write` | Hand-edited duplicate prose |

## 2. Deterministic CI gates

`scripts/verify_content.py` runs inside `python3 scripts/build_llms_txt.py --check` and is regression-tested by `scripts/test_verify_content.py`.

| Rule ID | Scope | Blocks when |
| --- | --- | --- |
| `CMD-01` | `README.md`, `docs/agent-install.md` | An `install.sh` command fails `--dry-run` or contradicts its follow-up `.../kura` binary path |
| `PLACE-01` | `site/index.html`, `README.md` | A commit hash (`commit <hex>`) appears outside `## Methodology` or URLs |
| `PLACE-02` | `site/index.html` (1+), `README.md` (3+) | Prose mixes benchmark-condition categories (CPU, governor, sampling, warmup, threads, build flags outside `<code>`) |
| `META-01` | `site/index.html` | Landing page contains `Wave N`, `0 errors`, `CI gates`, `clamped`, `env-skip`, `mutants`, or `non-test` |
| `INV-01` | `README.md` | A single line mixes 2+ repository inventory counts outside `## Methodology` |

Exempt a legitimate sentence with a reasoned comment on the line immediately above it:

```markdown
<!-- content-allow PLACE-02: governor is the subject of this note -->
```

## 3. Reusable prompts

### Authoring prompt

```text
Before drafting, state: SURFACE (landing|overview|reference|machine), READER,
and THESIS (one sentence).

- Lead with consequence, then mechanism, then evidence.
- Every number must support the sentence it sits in; otherwise link to it.
- Summarize test setup in one sentence and link to bench/README.md.
- Keep commit hashes, Wave tags, LOC/file inventories, and CI gate counts out
  of landing pages and overview prose.
- Verify commands against install.sh --dry-run and current CLI behavior.
```

### Editorial review prompt

```text
Review changed copy as a skeptical senior engineer.

BLOCK if:
1. A command, path, version, or number contradicts the source of truth.
2. A comparison mixes incompatible units, versions, or counting methods.
3. A claim exceeds its evidence ("prove", "all", "zero").

Deletion test: "If I delete this, does the reader lose understanding or only
reassurance?" Only reassurance -> move to bench/README.md or docs/.

Output: file:line | BLOCK/FIX/MOVE/CUT/KEEP | reason | replacement
```
