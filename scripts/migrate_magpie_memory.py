#!/usr/bin/env python3
"""Migrate active Magpie L1 memories into a kura wiki's memories/ store."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

WIKI_DOMAINS = ("markets", "systems", "ops", "notes")
MAX_POINTER_BYTES = 240
PATH_RE = re.compile(r"(?:markets|systems|ops|notes)/[a-z0-9/_-]+\.md")
BRACE_RE = re.compile(r"((?:markets|systems|ops|notes)/[a-z0-9/_-]*)\{([a-z0-9,_-]+)\}\.md")


def unquote_yaml(raw: str) -> str:
    s = raw.strip()
    if len(s) >= 2 and s[0] == "'" and s[-1] == "'":
        return s[1:-1].replace("''", "'")
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        out = s[1:-1].replace('\\"', '"').replace("\\\\", "\\")
        return out
    return s


def parse_magpie_memory(path: Path) -> dict[str, Any] | None:
    text = path.read_text(encoding="utf-8")
    if not text.startswith("---\n"):
        return None
    end = text.find("\n---\n", 4)
    if end == -1:
        return None
    fm_lines = text[4:end].splitlines()
    body = text[end + 5 :].strip()
    meta: dict[str, Any] = {"source_file": path.name, "tags": [], "source_agent": ""}
    in_sources = False
    for line in fm_lines:
        if in_sources:
            stripped = line.strip()
            if stripped.startswith("- ") or stripped.startswith("dir:") or stripped.startswith("at:"):
                if stripped.startswith("- agent:"):
                    meta["source_agent"] = unquote_yaml(stripped.split(":", 1)[1])
                continue
            if stripped.startswith("agent:") and not meta["source_agent"]:
                meta["source_agent"] = unquote_yaml(stripped.split(":", 1)[1])
                continue
            if line.startswith(" ") or line.startswith("\t"):
                continue
            in_sources = False
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        key = k.strip()
        val = v.strip()
        if key == "sources":
            in_sources = True
            continue
        if key == "tags" and val.startswith("[") and val.endswith("]"):
            inner = val[1:-1].strip()
            meta["tags"] = [unquote_yaml(p) for p in inner.split(",") if p.strip()]
        else:
            meta[key] = unquote_yaml(val)
    meta["text"] = body
    return meta


def sanitize_tags(raw_tags: list[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for t in raw_tags:
        s = t.strip().lower().replace(".", "-").replace("_", "-")
        s = re.sub(r"[^a-z0-9-]+", "", s)
        s = re.sub(r"-{2,}", "-", s).strip("-")
        if s and s not in seen:
            seen.add(s)
            out.append(s)
    return out


def index_wiki_pages(wiki_root: Path) -> set[str]:
    if wiki_root.is_symlink():
        raise SystemExit(f"ERROR: refusing symlinked --wiki-root: {wiki_root}")
    ids: set[str] = set()
    for dom in WIKI_DOMAINS:
        dd = wiki_root / dom
        if dd.is_symlink() or not dd.is_dir():
            continue
        for md in dd.rglob("*.md"):
            if md.is_symlink():
                continue
            ids.add(md.stem)
    return ids


def find_wiki_target(body: str, known_ids: set[str]) -> str:
    for m in BRACE_RE.finditer(body):
        prefix, group = m.group(1), m.group(2)
        for item in group.split(","):
            stem = Path(prefix + item.strip() + ".md").stem
            if stem in known_ids:
                return stem
    for m in PATH_RE.finditer(body):
        stem = Path(m.group(0)).stem
        if stem in known_ids:
            return stem
    return ""


def compact_bytes(text: str, max_bytes: int) -> str:
    s = " ".join(text.split())
    if len(s.encode("utf-8")) <= max_bytes:
        return s
    limit = max_bytes - 3
    trimmed = s.encode("utf-8")[:limit].decode("utf-8", errors="ignore")
    cut = max(trimmed.rfind(" "), trimmed.rfind("."), trimmed.rfind(","), trimmed.rfind(";"))
    if cut >= limit // 2:
        trimmed = trimmed[:cut].rstrip(" ,;:")
    return trimmed + "..."


def build_plan(magpie_dir: Path, wiki_root: Path, include_inferred: bool) -> list[dict[str, Any]]:
    if magpie_dir.is_symlink():
        raise SystemExit(f"ERROR: refusing symlinked --magpie-dir: {magpie_dir}")
    known_ids = index_wiki_pages(wiki_root)
    plan: list[dict[str, Any]] = []
    for fp in sorted(magpie_dir.glob("m_*.md")):
        if fp.is_symlink():
            print(f"WARN: skipping symlinked memory file: {fp.name}", file=sys.stderr)
            continue
        rec = parse_magpie_memory(fp)
        if rec is None or rec.get("status") != "active":
            continue
        origin = str(rec.get("origin", "agent")).lower()
        if not include_inferred and origin != "agent":
            continue
        raw_kind = str(rec.get("kind", "fact")).lower()
        text = str(rec.get("text", "")).strip()
        wiki_target = ""
        if raw_kind == "reference":
            wiki_target = find_wiki_target(text, known_ids)
            if wiki_target:
                kind = "wiki_pointer"
                text = compact_bytes(text, MAX_POINTER_BYTES)
            else:
                kind = "fact"
        else:
            kind = raw_kind
        plan.append({
            "source_file": rec["source_file"],
            "scope": str(rec.get("scope", "global")),
            "kind": kind,
            "wiki_target": wiki_target,
            "origin": origin,
            "tags": sanitize_tags(rec.get("tags", [])),
            "why": str(rec.get("why", "")).strip(),
            "source_agent": str(rec.get("source_agent", "")).strip(),
            "text": text,
            "bytes": len(text.encode("utf-8")),
        })
    return plan


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Migrate active Magpie memories into kura.")
    parser.add_argument("--magpie-dir", required=True, type=Path)
    parser.add_argument("--wiki-root", required=True, type=Path)
    parser.add_argument("--kura-bin", default=str(Path.home() / ".local/bin/kura"))
    parser.add_argument("--include-inferred", action="store_true")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", default=True)
    mode.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)

    plan = build_plan(args.magpie_dir.expanduser(), args.wiki_root.expanduser(), args.include_inferred)
    if not args.apply:
        print(f"DRY RUN: {len(plan)} memories planned")
        for item in plan:
            tgt = f" -> {item['wiki_target']}" if item["wiki_target"] else ""
            print(f"  {item['source_file']}  [{item['scope']}]  {item['kind']}{tgt}  {item['bytes']}B  tags={','.join(item['tags'])}")
        return 0

    results: list[dict[str, Any]] = []
    for item in plan:
        cmd = [
            args.kura_bin, "memory", "save",
            "--root", str(args.wiki_root.expanduser()),
            "--scope", item["scope"],
            "--kind", item["kind"],
            "--text", item["text"],
            "--origin", item["origin"],
            "--force", "--json",
        ]
        if item["tags"]:
            cmd += ["--tags", ",".join(item["tags"])]
        if item["why"]:
            cmd += ["--why", item["why"]]
        if item["wiki_target"]:
            cmd += ["--wiki-target", item["wiki_target"]]
        if item["source_agent"]:
            cmd += ["--source-agent", item["source_agent"]]
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if proc.returncode != 0:
            print(f"FAIL: {item['source_file']}: {proc.stdout} {proc.stderr}", file=sys.stderr)
            return 1
        data = json.loads(proc.stdout)
        results.append({"source_file": item["source_file"], "id": data["id"], "path": data["path"], "kind": item["kind"], "wiki_target": item["wiki_target"]})
    print(json.dumps({"migrated": len(results), "entries": results}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
