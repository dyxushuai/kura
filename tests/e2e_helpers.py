"""Shared synthetic fixture and IPC helpers for kura end-to-end tests."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import queue
import subprocess
import threading
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_KURA_BIN = REPO_ROOT / "kura"
UTC_TODAY = dt.datetime.now(dt.timezone.utc).date()
TODAY = UTC_TODAY.isoformat()
YESTERDAY = (UTC_TODAY - dt.timedelta(days=1)).isoformat()


def resolve_kura_bin() -> Path:
    """Return executable path for kura via KURA_BIN env var or REPO_ROOT/kura."""
    override = os.environ.get("KURA_BIN", "").strip()
    cand = Path(override) if override else DEFAULT_KURA_BIN
    if not (cand.is_file() and os.access(cand, os.X_OK)):
        raise FileNotFoundError(f"kura binary not found or not executable: {cand}")
    return cand.resolve()


def run_cmd(
    argv: list[str],
    cwd: Path | None = None,
    timeout: float = 30.0,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout, check=False)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def make_synthetic_evm_secret() -> str:
    """Build a synthetic EVM private key assignment at runtime to keep scanners clean."""
    prefix = "PRIVATE_" + "KEY=0x"
    return prefix + ("a" * 64)


def make_synthetic_pat_secret() -> str:
    """Build a synthetic PAT token at runtime to keep scanners clean."""
    prefix = "gh" + "p_"
    return prefix + ("A" * 36)


def write_source_snapshot(root: Path, slug: str, files: dict[str, str]) -> Path:
    snap_dir = root / "sources" / slug
    snap_dir.mkdir(parents=True, exist_ok=True)
    lines: list[str] = []
    for rel, content in sorted(files.items()):
        fp = snap_dir / rel
        fp.parent.mkdir(parents=True, exist_ok=True)
        raw = content.encode("utf-8")
        fp.write_bytes(raw)
        lines.append(f"{sha256_bytes(raw)}  {rel}")
    (snap_dir / "MANIFEST.sha256").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return snap_dir


def make_entity_md(
    page_id: str,
    title: str,
    *,
    status: str = "active",
    confidence: str = "high",
    observed_at: str = TODAY,
    updated: str = TODAY,
    tags: list[str] | None = None,
    aliases: list[str] | None = None,
    wallets: list[str] | None = None,
    sources: list[str] | None = None,
    body: str = "Entity summary.\n",
) -> str:
    lines = [
        "---",
        f"id: {page_id}",
        f"title: {title}",
        "kind: entity",
        "domain: markets",
        f"status: {status}",
        f"confidence: {confidence}",
        f"observed_at: {observed_at}",
        f"updated: {updated}",
        f"tags: [{', '.join(tags or ['sample', 'e2e'])}]",
    ]
    if aliases:
        lines.append(f"aliases: [{', '.join(aliases)}]")
    if wallets:
        lines.append("wallets:")
        lines.extend(f"  - {w}" for w in wallets)
    if sources:
        lines.append("sources:")
        lines.extend(f"  - {s}" for s in sources)
    lines.extend(["---", "", body.rstrip(), ""])
    return "\n".join(lines)


def make_note_md(
    page_id: str,
    title: str,
    body: str = "Note body.\n",
    *,
    status: str = "active",
    confidence: str = "high",
    updated: str = TODAY,
    tags: list[str] | None = None,
) -> str:
    lines = [
        "---",
        f"id: {page_id}",
        f"title: {title}",
        "kind: note",
        "domain: notes",
        f"status: {status}",
        f"confidence: {confidence}",
        f"updated: {updated}",
        f"tags: [{', '.join(tags or ['e2e'])}]",
        "---",
        "",
        body.rstrip(),
        "",
    ]
    return "\n".join(lines)


def seed_synthetic_wiki(dest: Path) -> Path:
    """Create a complete valid synthetic wiki fixture with zero personal data."""
    for dname in ("markets/entities", "markets/concepts", "markets/cases", "systems", "ops", "notes", "inbox"):
        (dest / dname).mkdir(parents=True, exist_ok=True)
    snap = f"{YESTERDAY}-sample"
    write_source_snapshot(
        dest,
        snap,
        {
            "metadata.json": json.dumps({"source": "synthetic", "observed_at": TODAY}) + "\n",
            "records.json": json.dumps({"count": 2}) + "\n",
        },
    )
    src_ref = f"sources/{snap}/records.json"
    (dest / "markets/entities/alpha-trader.md").write_text(
        make_entity_md(
            "alpha-trader",
            "Alpha Trader",
            aliases=["松风", "AlphaBot"],
            wallets=["0x1111111111111111111111111111111111111111"],
            sources=[src_ref],
            body=f"See [sample concept](../concepts/order-queue.md) and [sample case](../cases/{YESTERDAY}-sample-case.md).\n",
        ),
        encoding="utf-8",
    )
    (dest / "markets/entities/beta-trader.md").write_text(
        make_entity_md(
            "beta-trader",
            "Beta Trader",
            confidence="medium",
            aliases=["BetaBot"],
            wallets=["0x2222222222222222222222222222222222222222"],
            sources=[src_ref],
            body="References [alpha-trader](alpha-trader.md).\n\n## 尚未验证\n\n- Pending signer attribution.\n",
        ),
        encoding="utf-8",
    )
    (dest / "markets/concepts/order-queue.md").write_text(
        f"---\nid: order-queue\ntitle: Order Queue Concept\nkind: concept\ndomain: markets\nstatus: active\nconfidence: high\nupdated: {TODAY}\ntags: [market, queue]\nsources:\n  - "
        + src_ref
        + "\n---\n\nTracks [alpha-trader](../entities/alpha-trader.md) queue priority.\n",
        encoding="utf-8",
    )
    (dest / "markets/cases" / f"{YESTERDAY}-sample-case.md").write_text(
        f"---\nid: {YESTERDAY}-sample-case\ntitle: Sample Case {YESTERDAY}\nkind: case\ndomain: markets\nstatus: active\nconfidence: high\nevent_date: {YESTERDAY}\nobserved_at: {TODAY}\nupdated: {TODAY}\ntags: [case, sample]\nsources:\n  - "
        + src_ref
        + "\n---\n\nCase comparing [alpha-trader](../entities/alpha-trader.md) and [beta-trader](../entities/beta-trader.md).\n",
        encoding="utf-8",
    )
    (dest / "index.md").write_text(
        f"---\nid: index\ntitle: Synthetic wiki index\nkind: index\ndomain: root\nupdated: {TODAY}\n---\n\n# Synthetic wiki index\n\n<!-- kura:generated-index -->\n\n- [Alpha Trader](markets/entities/alpha-trader.md)\n- [Beta Trader](markets/entities/beta-trader.md)\n- [Order Queue Concept](markets/concepts/order-queue.md)\n- [Sample Case](markets/cases/{YESTERDAY}-sample-case.md)\n",
        encoding="utf-8",
    )
    (dest / "log.md").write_text(
        f"# Wiki operation log\n\n## [{TODAY}] ingest | synthetic fixture\n\n- Seeded synthetic wiki.\n",
        encoding="utf-8",
    )
    (dest / "README.md").write_text("# Synthetic Wiki\n", encoding="utf-8")
    (dest / "AGENTS.md").write_text("# Synthetic Agents\n", encoding="utf-8")
    return dest


class McpStdioClient:
    """Line-delimited JSON-RPC 2.0 client over stdio for kura."""

    def __init__(
        self,
        bin_path: Path,
        root: Path,
        timeout: float = 15.0,
        *,
        extra_args: list[str] | None = None,
        env: dict[str, str] | None = None,
    ) -> None:
        self.bin_path = bin_path
        self.root = root
        self.timeout = timeout
        self.extra_args = list(extra_args or [])
        self.env = env
        self._next_id = 1
        self._lines: queue.Queue[str | None] = queue.Queue()
        self.proc: subprocess.Popen[str] | None = None
        self._closed = False

    def __enter__(self) -> McpStdioClient:
        self.proc = subprocess.Popen(
            [str(self.bin_path), "mcp", "--root", str(self.root), *self.extra_args],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            bufsize=1,
            env=self.env,
        )

        def _pump() -> None:
            assert self.proc is not None and self.proc.stdout is not None
            for line in self.proc.stdout:
                self._lines.put(line)
            self._lines.put(None)

        threading.Thread(target=_pump, daemon=True).start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def _read_json_line(self) -> dict[str, Any]:
        try:
            line = self._lines.get(timeout=self.timeout)
        except queue.Empty as exc:
            raise TimeoutError(f"timed out waiting for MCP response after {self.timeout}s") from exc
        if line is None:
            stderr = self.proc.stderr.read() if self.proc and self.proc.stderr else ""
            raise EOFError(f"unexpected EOF from kura (stderr={stderr!r})")
        return json.loads(line)

    def send_raw_line(self, line: str) -> dict[str, Any]:
        assert self.proc is not None and self.proc.stdin is not None
        self.proc.stdin.write(line.rstrip("\n") + "\n")
        self.proc.stdin.flush()
        return self._read_json_line()

    def request(self, method: str, params: dict[str, Any] | None = None, req_id: int | None = None) -> dict[str, Any]:
        rid = self._next_id if req_id is None else req_id
        self._next_id = max(self._next_id, rid) + 1
        msg: dict[str, Any] = {"jsonrpc": "2.0", "id": rid, "method": method}
        if params is not None:
            msg["params"] = params
        return self.send_raw_line(json.dumps(msg))

    def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        assert self.proc is not None and self.proc.stdin is not None
        msg: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        self.proc.stdin.write(json.dumps(msg) + "\n")
        self.proc.stdin.flush()

    def call_tool(
        self,
        name: str,
        arguments: dict[str, Any] | None = None,
        *,
        omit_arguments: bool = False,
    ) -> tuple[dict[str, Any], dict[str, Any], bool]:
        params: dict[str, Any] = {"name": name}
        if not omit_arguments:
            params["arguments"] = arguments
        resp = self.request("tools/call", params)
        if "error" in resp:
            return resp, resp["error"], True
        result = resp["result"]
        return resp, json.loads(result["content"][0]["text"]), bool(result.get("isError", False))

    def close(self) -> int:
        if self._closed or self.proc is None:
            return 0
        self._closed = True
        if self.proc.stdin:
            self.proc.stdin.close()
        try:
            return self.proc.wait(timeout=5.0)
        except subprocess.TimeoutExpired:
            self.proc.terminate()
            return self.proc.wait(timeout=5.0)
