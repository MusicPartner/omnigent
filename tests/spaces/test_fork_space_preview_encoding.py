"""Fork tests: the space preview script reads UTF-8 pages whatever the host code page."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import omnigent

_PREVIEW = (
    Path(omnigent.__file__).parent / "resources" / "skills" / "space" / "scripts" / "preview.py"
)


def test_a_utf8_page_reaches_argument_checks_under_the_ansi_code_page(tmp_path: Path) -> None:
    """``-I`` ignores PYTHONUTF8, as an agent's plain ``python preview.py`` run does not set it.

    U+201D encodes to a 0x9D byte, which cp1252 cannot decode: reading the page with the
    locale encoding ended in a traceback instead of the width error.
    """
    page = tmp_path / "page.html"
    page.write_bytes("<p>“quoted”</p>\n".encode())

    completed = subprocess.run(
        [sys.executable, "-I", "-B", str(_PREVIEW), str(page), "--width", "abc"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        check=False,
    )

    assert completed.returncode == 2, completed.stderr
    assert "whole numbers" in completed.stderr
    assert "Traceback" not in completed.stderr
