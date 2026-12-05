"""Git helper that decodes output as UTF-8 so non-ASCII paths survive any Windows locale."""

from __future__ import annotations

import os
from typing import Any


def git_text_run(arguments: list[str], cwd: str, timeout: float) -> Any:
    """Run git with UTF-8 output, so paths such as ``Räksmörgås`` survive any locale."""
    import subprocess

    return subprocess.run(
        ["git", *arguments],
        cwd=cwd,
        env={**os.environ, "LC_ALL": "C", "GIT_TERMINAL_PROMPT": "0"},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )
