# How kura compares

This page compares `kura` with three common ways teams store context for AI coding agents: static prompt files alone, runtime-hosted local MCP memory servers, and database or cloud-backed agent memory platforms.

## Side-by-side comparison

| Dimension | Static prompt files (`CLAUDE.md`, `AGENTS.md`, `.cursor/rules`) | `kura` | Runtime-hosted local MCP servers (for example `basic-memory`, `mcp-memory-service`) | Database or cloud memory platforms (for example `Mem0`, `Zep`, `Graphiti`) |
| --- | --- | --- | --- | --- |
| Source of truth | Plain Markdown files edited by hand | Plain Markdown files (L0 soul, L1 memories, L2 wiki) with Git history | Local Markdown or embedded database, varies by tool | External graph, vector, relational DB, or hosted API |
| Runtime dependencies | None | One native binary (Blood `0.0.23`), SQLite FTS5 index derived under `.cache/` | Python or Node.js runtime and package environment | External services, containers, or hosted API keys |
| Concurrent write safety | Manual edits can overwrite changes | Exclusive `flock`, `expected_sha256` CAS, unified diff on `409` conflict | Varies by server; many use last-write-wins | Database transactions and API concurrency control |
| Cross-agent rule sync | Copy rules manually into each agent file | Built-in `kura soul` syncs 9 agent presets with drift checks | Not usually included | Prompt injection through SDK or API layer |
| Precision and abstention | Always loaded into prompt | `strict` mode drops weak matches; `recall` mode keeps low-confidence hits | Varies; many return top-K matches regardless of relevance | Varies; typically score-thresholded vector or graph retrieval |
| Offline privacy | Fully local | Fully local by default; optional `KURA_EMBED_URL` stays in `kura_cli` | Usually local unless external LLM or embedder keys are set | Cloud-hosted by default or self-hosted multi-service stack |
| MCP transports | Not applicable | `stdio` and Streamable HTTP `/mcp`, plus local REST `/api/*` | Usually `stdio`; HTTP varies by project | SDK/REST primary; MCP often added as a wrapper |
| Readability and recovery | Edit directly in any editor | Delete `.cache/` anytime and rebuild from Markdown | Depends on whether Markdown or SQL is primary | Requires DB export or admin tooling |

Note: This table compares architecture and operational model only. Run the reproducible suites in [Benchmarks](../bench/README.md) to measure retrieval and latency on your own hardware.

## Why split L0, L1, and L2

Static prompt files work well for short, always-on rules, but growing them into project handbooks wastes tokens in every session. Pure vector memory stores handle recall at scale, but they hide facts behind opaque database rows that engineers cannot review in a Git diff.

`kura` separates always-on instructions (`soul.md`, 4 KB budget), short scoped memories (`memories/`, 800 B cap), and compiled reference pages (`markets/`, `systems/`, `ops/`, `notes/`, 16 KB cap). Agents read short memories first and promote durable material into linked Markdown wiki pages.

## When not to use kura

Do not choose `kura` if your primary requirement is one of the following:

- **Shared multi-user cloud memory.** `kura` targets single-user local workspaces and uses advisory `flock` on local filesystems.
- **Distributed corpora beyond one host.** `kura` stores derived SQLite FTS5 and optional quantized `i8` vector indexes on a single machine. Large multi-million-document search clusters need a distributed search engine.
- **Multimodal or binary asset RAG.** `kura` indexes UTF-8 Markdown files only. It does not parse PDFs, images, audio, or video.
- **Environments where you cannot run Blood `0.0.23` or build a local binary.** Building from source requires the Blood `0.0.23` toolchain described in the [README](../README.md).
