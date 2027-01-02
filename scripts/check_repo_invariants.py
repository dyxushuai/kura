#!/usr/bin/env python3
"""Static repository invariant checks for dyxushuai/kura (local and CI)."""

from __future__ import annotations

import argparse
import datetime as dt
import re
import subprocess
import sys
from pathlib import Path

MAX_LINES = 500
EXCEPTION_RE = re.compile(
    r"kura-invariant-ok:\s*(?P<reason>[^()]+?)\s*\(expires\s+(?P<expires>\d{4}-\d{2}-\d{2}),\s*approved\s+(?P<approved>[^)\s]+)\)"
)
SECRET_RES = [
    ("ghp_token", re.compile(r"\bghp_[A-Za-z0-9]{36}\b")),
    ("github_pat", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b")),
    ("sk_token", re.compile(r"\bsk-[A-Za-z0-9]{20,}\b")),
    ("aws_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("private_key", re.compile(r"-----BEGIN [A-Z0-9 ]+PRIVATE KEY-----")),
]
PERSONAL_PATH_RE = re.compile(r"/(?:home|Users)/(?!user\b|runner\b|example\b)[a-zA-Z0-9._-]+/")
PERSONAL_TOKENS = (
    "192.168." + "1.1",
)
LEGACY_ROTATION_NAME = "kura-telemetry." + "prev.jsonl"
RECALL_OWNER_ALLOW = {
    "core/recall.blood",
}
VECTOR_SYNC_ALLOWED_FNS = {"sync_one_kind", "sync_embeddings"}
HOT_ZERO_COPY_FILES = {
    "runtime/embed/local.blood",
    "core/mem_index/l1.blood",
    "core/mem_index/l1_search.blood",
    "core/mem_index/l2.blood",
    "core/mem_index/l2_query.blood",
    "core/mem_index/l2_delta.blood",
    "core/mem_index/l2_hybrid.blood",
    "core/vector/rank.blood",
    "core/memory/index.blood",
    "core/maintain.blood",
    "core/maintain_mentions.blood",
    "core/validate.blood",
    "core/validate/sources.blood",
}
JSON_VALUE_RE = re.compile(r"std\.json\.Value\b|\bValue\.parse\b|\bdecode_value\b")
DOMAIN_ENUM_RE = re.compile(
    r"pub const (?:SEARCH_MODE|MEMORY_KIND|MEMORY_STATE|MEMORY_ORIGIN|WIKI_KIND|WIKI_STATUS|LOG_VERB)_ENUM\b"
)
TOOLCHAIN_VER_RE = re.compile(r'toolchain:\s*"(\d+\.\d+\.\d+)"')
KURA_VER_RE = re.compile(r'pub fn version\(\)\s*->\s*str\s*\{\s*"(\d+\.\d+\.\d+)"\s*\}')


def _check_version_ssot(root: Path, errors: list[str]) -> None:
    ws_path, fm_path = root / "workspace.blood", root / "core" / "frontmatter.blood"
    if not ws_path.is_file() or not fm_path.is_file():
        return
    m_tc = TOOLCHAIN_VER_RE.search(ws_path.read_text(encoding="utf-8"))
    m_kv = KURA_VER_RE.search(fm_path.read_text(encoding="utf-8"))
    if m_tc:
        tc = m_tc.group(1)
        tc_re = re.compile(rf"(?<![\d.]){re.escape(tc)}(?![\d.-])")
        for rel in (".github/workflows/ci.yml", ".github/workflows/release.yml", "README.md", "CITATION.cff", "scripts/install.sh", "site/index.html"):
            p = root / rel
            if p.is_file() and not tc_re.search(p.read_text(encoding="utf-8")):
                errors.append(f"[single_version_ssot] {rel}: missing Blood toolchain version {tc} (SSOT: workspace.blood)")
    if m_kv:
        kv = m_kv.group(1)
        kv_re = re.compile(rf"(?<![\d.]){re.escape(kv)}(?![\d.-])")
        for rel in ("CITATION.cff", "site/index.html"):
            p = root / rel
            if p.is_file() and not kv_re.search(p.read_text(encoding="utf-8")):
                errors.append(f"[single_version_ssot] {rel}: missing Kura version {kv} (SSOT: core/frontmatter.blood)")


def _iter_repo_files(root: Path) -> list[str]:
    if (root / ".git").exists():
        r = subprocess.run(
            ["git", "-C", str(root), "ls-files", "--cached", "--others", "--exclude-standard"],
            capture_output=True, text=True, check=False,
        )
        if r.returncode == 0:
            return sorted(set(line.strip() for line in r.stdout.splitlines() if line.strip()))
    found: list[str] = []
    for sub in ("embed", "core", "runtime", "app", "scripts", "tests", "bench", "docs", ".github"):
        d = root / sub
        if not d.is_dir():
            continue
        for p in sorted(d.rglob("*")):
            if p.is_file() and "__pycache__" not in p.parts:
                found.append(p.relative_to(root).as_posix())
    for p in sorted(root.glob("*.md")):
        if p.is_file():
            found.append(p.relative_to(root).as_posix())
    return sorted(set(found))


def _line_has_valid_exception(line: str, rel: str, lineno: int, today: dt.date, errors: list[str]) -> bool:
    if "kura-invariant-ok" not in line:
        return False
    m = EXCEPTION_RE.search(line)
    if not m:
        errors.append(
            f"[exception_format] {rel}:{lineno}: malformed kura-invariant-ok; "
            "expected 'kura-invariant-ok: <reason> (expires YYYY-MM-DD, approved <name>)'"
        )
        return False
    try:
        exp = dt.date.fromisoformat(m.group("expires"))
    except ValueError:
        errors.append(f"[exception_format] {rel}:{lineno}: invalid expiry date '{m.group('expires')}'")
        return False
    if exp < today:
        errors.append(f"[exception_expired] {rel}:{lineno}: exception expired on {exp.isoformat()} (today {today.isoformat()})")
        return False
    return True


_EFFECT_CLAUSE_RE = re.compile(r"\b(?:needs|fails)\s*\{[^{}]*\}")


def _strip_blood_sig_clauses(line: str) -> str:
    code = line.split("//", 1)[0]
    return _EFFECT_CLAUSE_RE.sub("", code)


def _extract_blood_fn_body(text: str, fn_name: str) -> tuple[int, str] | None:
    lines = text.splitlines()
    pat = re.compile(rf"^\s*(?:pub\s+|priv\s+)?fn\s+{re.escape(fn_name)}\b")
    start_idx = None
    for i, ln in enumerate(lines):
        if pat.match(ln):
            start_idx = i
            break
    if start_idx is None:
        return None
    depth = 0
    seen_open = False
    end_idx = len(lines)
    for j in range(start_idx, len(lines)):
        scan = _strip_blood_sig_clauses(lines[j]) if not seen_open else lines[j].split("//", 1)[0]
        opens = scan.count("{")
        closes = scan.count("}")
        depth += opens
        if opens > 0:
            seen_open = True
        depth -= closes
        if seen_open and depth <= 0:
            end_idx = j + 1
            break
    return start_idx + 1, "\n".join(lines[start_idx:end_idx])


def _check_embed_client_funs(rel: str, text: str, today: dt.date, errors: list[str]) -> None:
    lines = text.splitlines()
    cur_fn = ""
    depth = 0
    in_sig = False
    fn_pat = re.compile(r"^\s*(?:pub\s+|priv\s+)?fn\s+([A-Za-z_][A-Za-z0-9_]*)\b")
    for idx, ln in enumerate(lines, 1):
        m = fn_pat.match(ln)
        if m and depth == 0:
            cur_fn = m.group(1)
            in_sig = True
        if "reset_vector_space_for_sync(" in ln and cur_fn not in VECTOR_SYNC_ALLOWED_FNS:
            if not _line_has_valid_exception(ln, rel, idx, today, errors):
                errors.append(
                    f"[vector_space_boundary] {rel}:{idx}: reset_vector_space_for_sync( called in '{cur_fn}'; "
                    "only sync_one_kind/sync_embeddings may reset vector space (use kura_core.upsert_vector_batch_in_space for single writes)"
                )
        # Skip `needs { ... }` effect-clause braces so cur_fn stays set for the body.
        stripped = ln.strip()
        if in_sig and "needs {" in ln:
            pass
        else:
            depth += ln.count("{") - ln.count("}")
            if in_sig and stripped.endswith("{"):
                in_sig = False
        if not in_sig and depth <= 0:
            depth = 0
            cur_fn = ""


BLOOD_TRAPS = (
    ("i8x32.sdot", "core_or_app", "std.simd.i8x32.sdot is not a hardware intrinsic in Blood 0.0.25; use std.simd.i16x16.madd + i16x16.widen_i8 in core/vector/simd.blood"),
    ("PRAGMA temp_store", "core_nontest", "bsqlite rejects PRAGMA temp_store at runtime"),
    ("VALUES('rebuild')", "core_nontest", "bsqlite rejects FTS5 rebuild command at runtime (legacy FTS5 removed in 67575f0)"),
    ("SELECT COUNT(*) FROM docs", "core_nontest", "full-table COUNT(*) scans docs; read meta('doc_count') in core/index.blood"),
    ("std.tasks.", "core_nontest", "kura_core keeps caps [.Clock, .Fs, .Stdio] with zero std.tasks"),
    ("std.sys.Net", "core_nontest", "kura_core keeps caps [.Clock, .Fs, .Stdio] with zero network access"),
)
CACHE_MUTEX_SYSCALLS = (
    "stat_dir_paths_match(",
    "scan_domain_sigs(",
    "scan_domain_dirs(",
    "scan_memory_sigs(",
    "stat_file_sig(",
    "vec_sigs_stat(",
    "parse_single_doc_from_disk(",
    "open_kura_db_rw(",
)


def _check_cache_mutex_syscalls(rel: str, text: str, today: dt.date, errors: list[str]) -> None:
    lines = text.splitlines()
    markers = ("with_mutex<L2SnapSlot", "with_mutex<L1SnapSlot")
    for i, ln in enumerate(lines):
        if not any(m in ln for m in markers):
            continue
        depth = 0
        seen_open = False
        for j in range(i, len(lines)):
            cur = lines[j]
            depth += cur.count("{")
            if "{" in cur:
                seen_open = True
            depth -= cur.count("}")
            if seen_open:
                for call in CACHE_MUTEX_SYSCALLS:
                    if call in cur and not _line_has_valid_exception(cur, rel, j + 1, today, errors):
                        errors.append(
                            f"[no_syscalls_under_cache_mutex] {rel}:{j + 1}: filesystem call '{call}' inside "
                            "cache snapshot mutex; copy metadata out and stat outside the lock"
                        )
            if seen_open and depth <= 0:
                break


def check_repo(root: Path, today: dt.date) -> list[str]:
    errors: list[str] = []
    files = _iter_repo_files(root)
    self_rel = "scripts/check_repo_invariants.py"
    for rel in files:
        p = root / rel
        if not p.is_file():
            continue
        is_code = rel.endswith((".blood", ".py"))
        is_text = rel.endswith((".blood", ".py", ".md", ".sh", ".yml", ".yaml"))
        if not is_text:
            continue
        text = p.read_text(encoding="utf-8", errors="replace")
        lines = text.splitlines()
        is_test = rel.endswith("_tests.blood") or rel.startswith("tests/")

        # 1. line_limit
        if is_code and len(lines) > MAX_LINES:
            errors.append(
                f"[line_limit] {rel}: {len(lines)} lines exceeds {MAX_LINES}-line cap; "
                "split cohesive helpers into a sibling module"
            )

        is_self = rel == self_rel
        for idx, ln in enumerate(lines, 1):
            # 6. no_typographic_dashes
            if ("\u2014" in ln or "\u2013" in ln) and not _line_has_valid_exception(ln, rel, idx, today, errors):
                errors.append(
                    f"[no_typographic_dashes] {rel}:{idx}: contains em/en dash; replace with ASCII '-' or ':'"
                )

            if is_self:
                continue

            # Check malformed/expired exception even if no rule matched on this line.
            if "kura-invariant-ok" in ln:
                exc_ok = _line_has_valid_exception(ln, rel, idx, today, errors)
            else:
                exc_ok = False

            # 7. canonical_telemetry_rotation
            if LEGACY_ROTATION_NAME in ln and not exc_ok:
                errors.append(
                    f"[canonical_telemetry_rotation] {rel}:{idx}: uses legacy rotated filename '{LEGACY_ROTATION_NAME}'; "
                    "use kura_core.TELEMETRY_PREV_REL ('.cache/kura-telemetry.jsonl.1')"
                )

            # 5. no_secrets_or_personal_data
            for label, pat in SECRET_RES:
                if pat.search(ln) and not exc_ok:
                    errors.append(
                        f"[no_secrets_or_personal_data] {rel}:{idx}: potential {label} literal; use synthetic fixtures only"
                    )
            for tok in PERSONAL_TOKENS:
                if tok in ln and not exc_ok:
                    errors.append(
                        f"[no_secrets_or_personal_data] {rel}:{idx}: personal identifier '{tok}' found; use synthetic fixtures only"
                    )
            if PERSONAL_PATH_RE.search(ln) and not exc_ok:
                errors.append(
                    f"[no_secrets_or_personal_data] {rel}:{idx}: hardcoded user home path found; use $HOME, ~, or /home/user/"
                )

            # 2. single_recall_owner
            if (
                rel.endswith(".blood")
                and not is_test
                and rel not in RECALL_OWNER_ALLOW
                and ("pack_recall_response(" in ln or "finalize_recall_response(" in ln)
                and not exc_ok
            ):
                errors.append(
                    f"[single_recall_owner] {rel}:{idx}: direct recall assembly outside core/recall.blood; "
                    "use kura_core.prepare_recall_plan + kura_core.assemble_recall_response"
                )

            # 3a. vector_space_boundary (no raw upsert_vector_batch in runtime/ or app/)
            if (rel.startswith("runtime/") or rel.startswith("app/")) and rel.endswith(".blood") and not is_test:
                if "upsert_vector_batch(" in ln and not exc_ok:
                    top_dir = rel.split("/", 1)[0]
                    errors.append(
                        f"[vector_space_boundary] {rel}:{idx}: raw upsert_vector_batch( in {top_dir}/; "
                        "use kura_core.upsert_vector_batch_in_space from core/vector/space.blood"
                    )

            # 8. blood_runtime_traps
            if rel.endswith(".blood") and not is_test and (rel.startswith("embed/") or rel.startswith("core/") or rel.startswith("runtime/") or rel.startswith("app/")):
                for needle, scope, reason in BLOOD_TRAPS:
                    if scope == "core_nontest" and not rel.startswith("core/"):
                        continue
                    if needle in ln and not exc_ok:
                        errors.append(f"[blood_runtime_traps] {rel}:{idx}: forbidden '{needle}': {reason}")

            # 9. single_vec_cos_threshold
            if (
                rel.startswith("core/")
                and rel.endswith(".blood")
                and not is_test
                and rel != "core/vector/rank.blood"
                and "cos < 0.65" in ln
                and not exc_ok
            ):
                errors.append(
                    f"[single_vec_cos_threshold] {rel}:{idx}: hardcoded 'cos < 0.65'; "
                    "use effective_vec_cos_threshold(..., DEFAULT_VEC_COS_THRESHOLD) from core/vector/rank.blood"
                )

            # 11. single_sqlite_open_boundary
            if (
                (rel.startswith("embed/") or rel.startswith("core/") or rel.startswith("runtime/") or rel.startswith("app/"))
                and rel.endswith(".blood")
                and not is_test
                and rel != "core/safe_io.blood"
                and ("bsqlite.Database.open_rw(" in ln or "bsqlite.Database.open(" in ln)
                and not exc_ok
            ):
                errors.append(
                    f"[single_sqlite_open_boundary] {rel}:{idx}: raw bsqlite.Database.open* outside core/safe_io.blood; "
                    "use open_kura_db_rw / open_kura_db_path_rw / open_kura_db_ro"
                )

            # 12. Zero-copy ratchets (no json.Value, no prod std.bytes.of_str, no hot .get( clones)
            if (rel.startswith("embed/") or rel.startswith("core/") or rel.startswith("runtime/") or rel.startswith("app/")) and rel.endswith(".blood") and not is_test and not exc_ok:
                if JSON_VALUE_RE.search(ln):
                    errors.append(
                        f"[no_json_value] {rel}:{idx}: dynamic std.json.Value / decode_value in prod; "
                        "use @derive(std.Json) or std.json.Doc"
                    )
                if "std.bytes.of_str(" in ln:
                    errors.append(
                        f"[no_prod_of_str] {rel}:{idx}: std.bytes.of_str( copies the entire string; "
                        "bind a byte view (`let b: [u8] = s`) instead"
                    )
                if rel in HOT_ZERO_COPY_FILES and ".get(" in ln:
                    errors.append(
                        f"[no_hot_map_get_clone] {rel}:{idx}: Map.get( clones in hot zero-copy module; "
                        "use get_view or push_entry"
                    )
                if rel not in ("core/safe_io.blood", "core/soul.blood", "app/cli/soul.blood") and "std.sys.Fs.write_atomic(" in ln:
                    errors.append(
                        f"[single_safe_write_boundary] {rel}:{idx}: raw std.sys.Fs.write_atomic( outside core/safe_io.blood; "
                        "use write_safe_text_atomic or write_safe_bytes_atomic"
                    )
                if rel.startswith("app/http/") and any(
                    call in ln for call in (
                        "kura_core.validate_wiki(",
                        "kura_core.validate_wiki_at_policy(",
                        "kura_core.run_maintain(",
                        "kura_core.run_maintain_with_policy(",
                        "cache.search_wiki(",
                    )
                ):
                    errors.append(
                        f"[single_service_facade] {rel}:{idx}: direct validate/maintain/search_wiki call in app/http/; "
                        "route through KuraService in runtime/service.blood"
                    )
                if rel.startswith("app/http/") and not is_test and ("register_http_routes" in ln or ": http.App" in ln):
                    errors.append(
                        f"[single_route_table] {rel}:{idx}: duplicate http.App / register_http_routes in app/http/; "
                        "use KuraHttpExchange and register_exchange_routes"
                    )
                if rel != "core/schema.blood" and DOMAIN_ENUM_RE.search(ln):
                    errors.append(
                        f"[single_domain_enums] {rel}:{idx}: duplicate domain *_ENUM constant outside core/schema.blood"
                    )
                if (rel.startswith("app/http/") or rel.startswith("app/mcp/")) and ("bsqlite." in ln or "upsert_vector_batch" in ln):
                    errors.append(
                        f"[package_isolation] {rel}:{idx}: direct bsqlite/upsert_vector_batch in transport layer; "
                        "route through KuraService / McpBackend"
                    )

        # 3b. vector_space_boundary (reset_vector_space_for_sync restricted to sync fns in runtime/ and app/)
        if (rel.startswith("runtime/") or rel.startswith("app/")) and rel.endswith(".blood") and not is_test:
            _check_embed_client_funs(rel, text, today, errors)

        # 10. no_syscalls_under_cache_mutex
        if rel in ("runtime/cache.blood", "runtime/cache_l2.blood"):
            _check_cache_mutex_syscalls(rel, text, today, errors)

        # 11. package_isolation manifests
        if rel == "embed/package.blood":
            if "caps: []" not in text or "test_caps: []" not in text:
                errors.append("[package_isolation] embed/package.blood: kura_embed must declare caps: [] and test_caps: []")
        elif rel == "core/package.blood":
            if "allow_ffi: true" in text:
                errors.append("[package_isolation] core/package.blood: kura_core must not declare allow_ffi: true")
            if 'name: "gguf"' in text or 'name: "diff"' in text:
                errors.append("[package_isolation] core/package.blood: kura_core must not depend on gguf or diff")
        elif rel == "app/package.blood":
            if 'name: "bsqlite"' in text:
                errors.append("[package_isolation] app/package.blood: kura_cli must not depend directly on bsqlite")

        # 4. http_get_readonly
        if rel in ("app/http/server.blood", "app/http/search.blood"):
            res = _extract_blood_fn_body(text, "handle_api_search")
            if res is not None:
                start_ln, body = res
                if "IndexOptions" not in body or "rebuild: false" not in body or "in_memory: false" not in body:
                    errors.append(
                        f"[http_get_readonly] {rel}:{start_ln}: handle_api_search must pass "
                        "IndexOptions { rebuild: false, in_memory: false, ... } and reject mutating GET params "
                        "(direct callers to POST /api/maintain)"
                    )

    _check_version_ssot(root, errors)
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check dyxushuai/kura repository invariants.")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parent.parent)
    parser.add_argument("--today", default=dt.date.today().isoformat())
    args = parser.parse_args(argv)
    today = dt.date.fromisoformat(args.today)
    errs = check_repo(args.root.resolve(), today)
    if errs:
        for e in errs:
            print(e, file=sys.stderr)
        print(f"FAIL: {len(errs)} invariant violation(s)", file=sys.stderr)
        return 1
    print("OK: all kura repo invariants passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
