"""Windows-only: caller ``--settings`` composition without POSIX-only file and shell forms."""

from __future__ import annotations

import errno
import functools
import os
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from omnigent._platform import IS_WINDOWS


def wrap_read_caller_settings(original: Callable[..., str]) -> Callable[..., str]:
    """Refuse a linked settings file by checking the path where ``O_NOFOLLOW`` is missing."""

    @functools.wraps(original)
    def read(path: Path, *, nofollow: bool = False) -> str:
        if not nofollow or hasattr(os, "O_NOFOLLOW"):
            return original(path, nofollow=nofollow)
        if path.is_symlink() or path.is_junction():
            raise OSError(errno.ELOOP, "Claude settings file must not be a link", str(path))
        return original(path)

    return read


def wrap_merge_caller_settings(
    original: Callable[..., dict[str, Any]],
) -> Callable[..., dict[str, Any]]:
    """On Windows, give the merged settings the Windows form of the ``statusLine`` shim."""

    @functools.wraps(original)
    def merge(
        settings: dict[str, Any], callers: list[dict[str, Any]], bridge_dir: Path
    ) -> dict[str, Any]:
        merged = original(settings, callers, bridge_dir)
        status_line = merged.get("statusLine")
        if IS_WINDOWS and isinstance(status_line, dict):
            from omnigent.harnesses.claude_native.windows_hooks import rewrite_status_line

            merged["statusLine"] = rewrite_status_line(status_line, sys.executable, bridge_dir)
        return merged

    return merge
