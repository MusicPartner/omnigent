"""An agent's shell on a Windows host previews a page with non-ASCII text."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

import omnigent
from omnigent._platform import default_shell_argv
from omnigent.cli import _build_host_daemon_env

_PREVIEW = (
    Path(omnigent.__file__).parent / "resources" / "skills" / "space" / "scripts" / "preview.py"
)


@pytest.mark.windows_only(reason="other systems read files as UTF-8 by default")
def test_a_page_with_umlauts_is_read_in_an_agents_shell(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The shell inherits the UTF-8 mode that the host starts with; U+201D is no ANSI byte."""
    monkeypatch.delenv("PYTHONUTF8", raising=False)
    page = tmp_path / "page.html"
    page.write_bytes("<p>Größe “äöü”</p>\n".encode())

    completed = subprocess.run(
        [
            *default_shell_argv("call %PREVIEW_PYTHON% -B %PREVIEW_SCRIPT% %PREVIEW_PAGE%"),
            "--width",
            "abc",
        ],
        env={
            **_build_host_daemon_env(server_url=None),
            "PREVIEW_PYTHON": f'"{sys.executable}"',
            "PREVIEW_SCRIPT": f'"{_PREVIEW}"',
            "PREVIEW_PAGE": f'"{page}"',
        },
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        check=False,
    )

    # The width is checked after the page is read.
    assert completed.returncode == 2, completed.stderr
    assert "whole numbers" in completed.stderr
