"""Filesystem calls for validated paths, using no-follow handles on Windows."""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from pathlib import Path

from omnigent._platform import IS_WINDOWS

_IO_REPARSE_TAG_MOUNT_POINT = 0xA0000003


def stat(path: Path) -> os.stat_result:
    if IS_WINDOWS:
        from omnigent.windows_reparse import resolved_stat

        return resolved_stat(path)
    return path.stat()


def lstat(path: Path | str) -> os.stat_result:
    if IS_WINDOWS:
        from omnigent.windows_reparse import is_reparse_stat, resolved_stat
        from omnigent.windows_workspace_links import as_link

        info = resolved_stat(Path(path), allow_link=True)
        return as_link(info) if is_reparse_stat(info) else info
    return path.lstat() if isinstance(path, Path) else os.lstat(path)


def listing_lstat(path: Path) -> tuple[os.stat_result, bool]:
    """Return the entry's own metadata and whether it is a directory junction."""
    if IS_WINDOWS:
        from omnigent.windows_reparse import is_reparse_stat, open_resolved, reparse_tag

        fd = open_resolved(path, allow_link=True)
        try:
            info = os.fstat(fd)
            junction = is_reparse_stat(info) and reparse_tag(fd) == _IO_REPARSE_TAG_MOUNT_POINT
            return info, junction
        finally:
            os.close(fd)
    return path.lstat(), False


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


def download_target(path: str, resolved: Path, root: Path, validate: Callable[[str], str]) -> str:
    if IS_WINDOWS:
        return str(resolved.relative_to(root)) if resolved.is_relative_to(root) else str(resolved)
    return validate(path) or "."
