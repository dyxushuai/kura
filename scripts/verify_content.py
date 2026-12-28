#!/usr/bin/env python3
"""Tiered content and install-command contract gates for kura."""

from __future__ import annotations

import os
import re
import shlex
import subprocess
import tempfile
from pathlib import Path

CONDITION_CATEGORIES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("governor", re.compile(r"\b(governor|powersave)\b", re.I)),
    ("sampling", re.compile(r"\bmedian of \d+|\b\d+ interleaved\b", re.I)),
    ("warmup", re.compile(r"\b\d+ warmups?\b", re.I)),
    ("cpu", re.compile(r"\b(Ryzen|Xeon|EPYC|Core i[3579]|Apple M\d)\b", re.I)),
    ("threads", re.compile(r"\b\d+ threads\b", re.I)),
    ("build", re.compile(r"--release\b|--lto\b|\bbuild profile\b", re.I)),
)

INVENTORY_CATEGORIES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("file_count", re.compile(r"\b\d[\d,]*\s+(?:non-test|production|test)?\s*(?:`?\.\w+`?\s+)?files\b", re.I)),
    ("line_count", re.compile(r"\b\d[\d,]*\s+(?:non-test|production|test)\s+lines\b", re.I)),
    ("mutant_count", re.compile(r"\b\d[\d,]*\s+(?:negative-control\s+)?mutants?\b", re.I)),
    ("env_skip", re.compile(r"\b\d[\d,]*\s+env(?:ironment)?\s+skips?\b", re.I)),
    ("ci_gate", re.compile(r"\b\d+\s*/\s*\d+\s+CI\s+gates?\b", re.I)),
)

COMMIT_HASH_RE = re.compile(r"\bcommit\s+`?[0-9a-f]{7,}`?\b", re.I)

LANDING_FORBIDDEN: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("wave_tag", re.compile(r"\bwave\s+\d+\b", re.I)),
    ("zero_errors", re.compile(r"\b0 errors\b", re.I)),
    ("ci_gates", re.compile(r"\bci gates?\b", re.I)),
    ("clamped", re.compile(r"\bclamped\b", re.I)),
    ("env_skipped", re.compile(r"\benv[- ]skip(?:s|ped)?\b", re.I)),
    ("mutant", re.compile(r"\bmutants?\b", re.I)),
    ("non_test", re.compile(r"\bnon-test\b", re.I)),
)

ALLOW_RE = re.compile(r"<!--\s*content-allow\s+([A-Z0-9-]+)\s*:\s*[^-]+-->")
URL_RE = re.compile(r"https?://[^\s)>\]]+")
CODE_SPAN_RE = re.compile(r"`[^`\n]+`")


def _has_allow(prev_line: str, rule_id: str) -> bool:
    m = ALLOW_RE.search(prev_line)
    return bool(m and m.group(1) == rule_id)


def _expand_home(raw: str, fake_home: str) -> str:
    cleaned = raw.strip("'\"")
    if cleaned.startswith("~/"):
        return str(Path(fake_home) / cleaned[2:])
    if cleaned.startswith("$HOME/"):
        return str(Path(fake_home) / cleaned[6:])
    if cleaned.startswith("${HOME}/"):
        return str(Path(fake_home) / cleaned[8:])
    return cleaned


def check_landing_html(raw_html: str, rel_path: str) -> list[str]:
    errors: list[str] = []
    body_only = re.sub(r"<script\b[^>]*>.*?</script>", "", raw_html, flags=re.S | re.I)
    body_only = re.sub(r"<style\b[^>]*>.*?</style>", "", body_only, flags=re.S | re.I)
    prose_only = re.sub(r"<pre\b[^>]*>.*?</pre>", " ", body_only, flags=re.S | re.I)
    prose_only = re.sub(r"<code\b[^>]*>.*?</code>", " ", prose_only, flags=re.S | re.I)
    prose_only = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", prose_only))
    visible_text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", body_only))

    cm = COMMIT_HASH_RE.search(prose_only)
    if cm:
        errors.append(f"[PLACE-01] {rel_path}: landing page contains commit hash ('{cm.group(0)}')")

    for label, pat in CONDITION_CATEGORIES:
        m = pat.search(prose_only)
        if m:
            errors.append(f"[PLACE-02] {rel_path}: landing page contains benchmark condition ({label}: '{m.group(0)}')")

    for label, pat in LANDING_FORBIDDEN:
        m = pat.search(visible_text)
        if m:
            errors.append(f"[META-01] {rel_path}: landing page contains internal/audit phrase ({label}: '{m.group(0)}')")

    return errors


def check_readme_prose(markdown: str, rel_path: str) -> list[str]:
    errors: list[str] = []
    in_fence = False
    in_methodology = False
    prev_line = ""
    for raw in markdown.splitlines():
        if raw.lstrip().startswith("```"):
            in_fence = not in_fence
            prev_line = raw
            continue
        if in_fence:
            prev_line = raw
            continue
        if re.match(r"^#{1,3}\s+", raw):
            in_methodology = bool(re.match(r"^#{2,3}\s+methodology\b", raw, re.I))
            prev_line = raw
            continue
        trimmed = raw.strip()
        if not trimmed or trimmed.startswith("<!--") or in_methodology:
            prev_line = raw
            continue

        prose_no_urls = URL_RE.sub(" ", trimmed)
        prose = CODE_SPAN_RE.sub(" ", prose_no_urls)

        cm = COMMIT_HASH_RE.search(prose_no_urls)
        if cm and not _has_allow(prev_line, "PLACE-01"):
            errors.append(f"[PLACE-01] {rel_path}: contains commit hash ('{cm.group(0)}') outside ## Methodology")

        cond_hits = [k for k, pat in CONDITION_CATEGORIES if pat.search(prose)]
        if len(cond_hits) >= 3 and not _has_allow(prev_line, "PLACE-02"):
            errors.append(f"[PLACE-02] {rel_path}: mixes {len(cond_hits)} test conditions ({', '.join(cond_hits)})")

        inv_hits = [k for k, pat in INVENTORY_CATEGORIES if pat.search(trimmed)]
        if len(inv_hits) >= 2 and not _has_allow(prev_line, "INV-01"):
            errors.append(f"[INV-01] {rel_path}: mixes {len(inv_hits)} inventory counts ({', '.join(inv_hits)})")

        prev_line = raw
    return errors


def check_install_commands(markdown: str, rel_path: str, install_script: Path) -> list[str]:
    errors: list[str] = []
    if not install_script.is_file():
        return errors

    for m in re.finditer(r"```(?:sh|bash)\r?\n(.*?)```", markdown, flags=re.S):
        block = m.group(1)
        install_line = next(
            (ln.strip() for ln in block.splitlines() if "dyxushuai/kura/main/scripts/install.sh" in ln and re.search(r"\|\s*(?:ba)?sh\b", ln)),
            None,
        )
        if not install_line:
            continue

        dash = re.search(r"\|\s*(?:ba)?sh\s+-s\s+--\s+(.+)$", install_line)
        args = shlex.split(dash.group(1)) if dash else []
        if "--dry-run" not in args:
            args.append("--dry-run")
        if not any(a == "--version" or a.startswith("--version=") for a in args):
            args.extend(["--version", "v0.0.0"])

        with tempfile.TemporaryDirectory(prefix="kura-cmd-contract-") as fake_home:
            env = dict(os.environ)
            env["HOME"] = fake_home
            proc = subprocess.run(
                ["bash", str(install_script), *args],
                env=env,
                text=True,
                capture_output=True,
                check=False,
            )
            if proc.returncode != 0:
                errors.append(f"[CMD-01] {rel_path}: install.sh dry-run failed ({proc.returncode}): {proc.stderr.strip()}")
                continue
            dm = re.search(r"^destination:\s*(.+)$", proc.stdout, flags=re.M)
            if not dm:
                continue
            actual_dest = dm.group(1).strip()
            for ln in block.splitlines():
                s = ln.strip()
                if not s or s.startswith("#") or s == install_line:
                    continue
                tm = re.match(r'^((?:"[^"]*"|\'[^\']*\'|\S+)/kura)(?:\s|$)', s)
                if not tm:
                    continue
                invoked = _expand_home(tm.group(1), fake_home)
                if invoked != actual_dest:
                    errors.append(
                        f"[CMD-01] {rel_path}: invokes '{tm.group(1)}' ({invoked}) "
                        f"but install.sh --dry-run writes to '{actual_dest}'"
                    )
    return errors


def verify_content_contracts(root: Path) -> list[str]:
    errors: list[str] = []
    idx = root / "site" / "index.html"
    if idx.is_file():
        errors.extend(check_landing_html(idx.read_text(encoding="utf-8"), "site/index.html"))

    install_script = root / "scripts" / "install.sh"
    for rel in ("README.md", "docs/agent-install.md"):
        fp = root / rel
        if fp.is_file():
            md = fp.read_text(encoding="utf-8")
            if rel == "README.md":
                errors.extend(check_readme_prose(md, rel))
            errors.extend(check_install_commands(md, rel, install_script))
    return errors
