"""Filesystem calls for validated paths, using no-follow handles on Windows."""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from pathlib import Path

from omnigent._platform import IS_WINDOWS


def stat(path: Path) -> os.stat_result:
    if IS_WINDOWS:
        from omnigent.windows_reparse import resolved_stat

        return resolved_stat(path)
    return path.stat()


def lstat(path: Path | str) -> os.stat_result:
    if IS_WINDOWS:
        from omnigent.windows_reparse import resolved_stat

        return resolved_stat(Path(path), allow_link=True)
    return path.lstat() if isinstance(path, Path) else os.lstat(path)


def listdir(path: Path) -> list[str]:
    if IS_WINDOWS:
        from omnigent.windows_reparse import resolved_listdir

        return resolved_listdir(path)
    return os.listdir(path)


def walk(start: str) -> Iterator[tuple[str, list[str], list[str]]]:
    if IS_WINDOWS:
        from omnigent.windows_reparse import resolved_walk

        return resolved_walk(start)
    return os.walk(start)


def open_read(path: Path, posix_flags: int) -> int:
    if IS_WINDOWS:
        from omnigent.windows_reparse import GENERIC_READ, open_resolved

        return open_resolved(path, GENERIC_READ)
    return os.open(path, posix_flags)


def download_target(path: str, resolved: Path, validate: Callable[[str], str]) -> str:
    # The Windows probe cannot traverse the original in-root junction.
    return str(resolved) if IS_WINDOWS else validate(path) or "."
