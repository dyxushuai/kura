#!/usr/bin/env python3
"""Runner for kura end-to-end tests."""

from __future__ import annotations

import argparse
import os
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
TESTS_DIR = REPO_ROOT / "tests"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run kura E2E tests.")
    parser.add_argument("--bin", dest="kura_bin", help="Override path to kura executable.")
    parser.add_argument("--parity-root", help="Optional external wiki repo root for 22-query parity checks.")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)

    if args.kura_bin:
        os.environ["KURA_BIN"] = args.kura_bin
    if args.parity_root:
        os.environ["KURA_PARITY_ROOT"] = args.parity_root

    if str(TESTS_DIR) not in sys.path:
        sys.path.insert(0, str(TESTS_DIR))

    suite = unittest.TestLoader().discover(str(TESTS_DIR), pattern="test_e2e_kura.py")
    result = unittest.TextTestRunner(verbosity=2 if args.verbose else 1).run(suite)
    if not result.wasSuccessful() or result.testsRun == 0:
        return 1
    if args.parity_root and result.skipped:
        print(f"FAIL: unexpected skipped tests: {result.skipped}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
