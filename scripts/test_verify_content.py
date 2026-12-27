#!/usr/bin/env python3
"""Regression fixtures for scripts/verify_content.py."""

from __future__ import annotations

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from verify_content import check_install_commands, check_landing_html, check_readme_prose  # noqa: E402


def main() -> int:
    root = Path(__file__).resolve().parent.parent
    install_script = root / "scripts" / "install.sh"

    # Negative fixtures (must fail)
    errs = check_landing_html(
        "<main><p>Pure-Blood GGUF (Wave 5, commit 594164b). 12/12 CI gates.</p></main>",
        "fixture.html",
    )
    assert any("PLACE-01" in e for e in errs), errs
    assert any("META-01" in e for e in errs), errs

    errs = check_readme_prose(
        "Measured on AMD Ryzen 7 (16 threads, powersave governor, median of 9 runs after 2 warmups).",
        "fixture.md",
    )
    assert any("PLACE-02" in e for e in errs), errs

    errs = check_readme_prose(
        "The workspace has 386 production files and 150,585 production lines.",
        "fixture.md",
    )
    assert any("INV-01" in e for e in errs), errs

    bad_cmd = (
        "```sh\n"
        "curl -fsSL https://raw.githubusercontent.com/dyxushuai/kura/main/scripts/install.sh | sh\n"
        "~/.local/opt/kura/bin/kura --version\n"
        "```\n"
    )
    errs = check_install_commands(bad_cmd, "fixture.md", install_script)
    assert any("CMD-01" in e for e in errs), errs

    # Positive fixtures (must pass)
    assert not check_landing_html(
        "<main><p>Install from source:</p><pre><code>blood build --release --lto thin</code></pre></main>",
        "fixture.html",
    )

    assert not check_readme_prose(
        "Measured on Linux against Apache Lucene. See bench/README.md for full tables.\n",
        "fixture.md",
    )

    exempt = (
        "<!-- content-allow PLACE-02: methodology note -->\n"
        "Measured on AMD Ryzen 7 (16 threads, powersave governor, median of 9 runs).\n"
    )
    assert not check_readme_prose(exempt, "fixture.md")

    good_cmd = (
        "```sh\n"
        "curl -fsSL https://raw.githubusercontent.com/dyxushuai/kura/main/scripts/install.sh | sh\n"
        "~/.local/bin/kura --version\n"
        "```\n"
    )
    assert not check_install_commands(good_cmd, "fixture.md", install_script)

    print("OK: kura verify_content fixtures passed (4 negative, 4 positive)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
