"""Shared synthetic fixture and IPC helpers for kura end-to-end tests."""

from __future__ import annotations

import datetime as dt
import hashlib
import http.client
import json
import os
import re
import signal
import subprocess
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


class McpHttpClient:
    """Streamable HTTP JSON-RPC 2.0 client over POST /mcp backed by kura serve."""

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
        self.proc: subprocess.Popen[str] | None = None
        self.conn: http.client.HTTPConnection | None = None
        self.base_url = ""
        self._closed = False
        self.session_id: str | None = None
        self.protocol_version: str | None = None

    def __enter__(self) -> McpHttpClient:
        self.proc = subprocess.Popen(
            [str(self.bin_path), "serve", "--root", str(self.root), "--host", "127.0.0.1", "--port", "0", *self.extra_args],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            env=self.env,
        )
        assert self.proc.stderr is not None
        line = self.proc.stderr.readline()
        m = re.search(r"http://([^:\s]+):(\d+)/mcp", line)
        if not m:
            rest = self.proc.stderr.read()
            self.proc.kill()
            self.proc.wait(timeout=5.0)
            raise RuntimeError(f"failed to start kura serve (line={line!r}, stderr={rest!r})")
        host, port = m.group(1), int(m.group(2))
        self.base_url = f"http://{host}:{port}"
        self.conn = http.client.HTTPConnection(host, port, timeout=self.timeout)
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def send_raw_bytes(
        self,
        data: bytes,
        *,
        headers: dict[str, str] | None = None,
        use_session: bool = True,
    ) -> tuple[int, dict[str, Any]]:
        assert self.conn is not None
        hdrs = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        if use_session and self.session_id is not None:
            hdrs["Mcp-Session-Id"] = self.session_id
        if use_session and self.protocol_version is not None:
            hdrs["MCP-Protocol-Version"] = self.protocol_version
        if headers:
            hdrs.update(headers)
        self.conn.request("POST", "/mcp", body=data, headers=hdrs)
        resp = self.conn.getresponse()
        sid = resp.getheader("Mcp-Session-Id")
        if sid:
            self.session_id = sid
        raw = resp.read().decode("utf-8")
        parsed = json.loads(raw) if raw.strip() else {}
        res_obj = parsed.get("result")
        if isinstance(res_obj, dict) and isinstance(res_obj.get("protocolVersion"), str):
            self.protocol_version = res_obj["protocolVersion"]
        return resp.status, parsed

    def ensure_session(self) -> None:
        if self.session_id is not None:
            return
        r = self.request(
            "initialize",
            {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "e2e", "version": "1"}},
        )
        if "result" not in r:
            raise AssertionError(f"failed to initialize MCP session: {r}")
        self.notify("notifications/initialized")

    def send_raw_line(self, line: str, *, use_session: bool = True) -> dict[str, Any]:
        _, parsed = self.send_raw_bytes(line.rstrip("\r\n").encode("utf-8"), use_session=use_session)
        return parsed

    def request(self, method: str, params: dict[str, Any] | None = None, req_id: int | None = None) -> dict[str, Any]:
        is_modern = (method == "server/discover") or (
            isinstance(params, dict)
            and isinstance(params.get("_meta"), dict)
            and "io.modelcontextprotocol/protocolVersion" in params["_meta"]
        )
        use_session = True
        if method == "initialize":
            params = dict(params or {})
            params.setdefault("protocolVersion", "2025-11-25")
            params.setdefault("capabilities", {})
            params.setdefault("clientInfo", {"name": "e2e", "version": "1"})
            use_session = False
        elif is_modern:
            use_session = False
        elif self.session_id is None:
            self.ensure_session()
        rid = self._next_id if req_id is None else req_id
        self._next_id = max(self._next_id, rid) + 1
        msg: dict[str, Any] = {"jsonrpc": "2.0", "id": rid, "method": method}
        if params is not None:
            msg["params"] = params
        return self.send_raw_line(json.dumps(msg), use_session=use_session)

    def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        msg: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        st, _ = self.send_raw_bytes(json.dumps(msg).encode("utf-8"))
        if st != 202:
            raise AssertionError(f"expected HTTP 202 for notification {method}, got {st}")

    def call_tool(
        self,
        name: str,
        arguments: dict[str, Any] | None = None,
        *,
        omit_arguments: bool = False,
    ) -> tuple[dict[str, Any], dict[str, Any], bool]:
        self.ensure_session()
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
        if self.conn is not None:
            self.conn.close()
        self.proc.send_signal(signal.SIGTERM)
        try:
            return self.proc.wait(timeout=5.0)
        except subprocess.TimeoutExpired:
            self.proc.terminate()
            return self.proc.wait(timeout=5.0)
