"""End-to-end checks for scripts/install.sh generated systemd ExecStart and dry-run mode."""

import json
import os
import re
import shlex
import socket
import subprocess
import tempfile
import time
import unittest
import urllib.request
from pathlib import Path

from e2e_helpers import resolve_kura_bin


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class TestInstallerScript(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.repo_root = Path(__file__).resolve().parent.parent
        cls.script = cls.repo_root / "scripts" / "install.sh"
        cls.bin = resolve_kura_bin()

    def test_install_sh_syntax_dry_run_and_execstart_boots(self) -> None:
        chk = subprocess.run(["sh", "-n", str(self.script)], capture_output=True, text=True, check=False)
        self.assertEqual(chk.returncode, 0, chk.stderr)

        text = self.script.read_text(encoding="utf-8")
        m = re.search(r"^ExecStart=(.+)$", text, flags=re.MULTILINE)
        self.assertIsNotNone(m, "scripts/install.sh missing ExecStart= template")
        exec_tpl = m.group(1)
        for dead in ("--maintain-interval", "--maintain-stale-days", "--maintain-inbox-days", "--no-maintain-optimize", "--run-on-start"):
            self.assertNotIn(dead, exec_tpl)

        with tempfile.TemporaryDirectory(prefix="kura-inst-e2e-") as td:
            root = Path(td) / "wiki"
            root.mkdir(parents=True, exist_ok=True)
            bad_ws = subprocess.run(
                ["sh", str(self.script), "--dry-run", "--setup", "--version", "v0.5.2", "--root", "/tmp/my wiki"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(bad_ws.returncode, 0)
            self.assertIn("whitespace", bad_ws.stderr)

            dry = subprocess.run(
                ["sh", str(self.script), "--dry-run", "--setup", "--version", "v0.5.2", "--root", str(root)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(dry.returncode, 0, dry.stderr)
            self.assertIn("setup: yes", dry.stdout)

            port = _pick_free_port()
            cmd_str = (
                exec_tpl.replace("${kura_bin}", str(self.bin))
                .replace("${ROOT}", str(root))
                .replace("${PORT}", str(port))
            )
            proc = subprocess.Popen(
                shlex.split(cmd_str),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env={**os.environ, "KURA_NO_TELEMETRY": "1"},
            )
            try:
                health = None
                for _ in range(40):
                    if proc.poll() is not None:
                        _, err = proc.communicate(timeout=2)
                        self.fail(f"ExecStart exited early ({proc.returncode}): {err}")
                    try:
                        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=0.5) as resp:
                            health = json.loads(resp.read().decode("utf-8"))
                            break
                    except Exception:
                        time.sleep(0.1)
                self.assertIsNotNone(health, "installer ExecStart never became healthy")
                self.assertTrue(health.get("ok"))
                self.assertNotIn("scheduler", health)
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=2)
