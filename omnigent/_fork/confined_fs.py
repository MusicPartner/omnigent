"""Filesystem calls for validated paths, using no-follow handles on Windows.

The one adapter behind the upstream files that read, list, search or move inside a
workspace: each calls the function here in place of its ``os`` or ``Path`` call.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING

from omnigent._platform import IS_WINDOWS

if TYPE_CHECKING:
    from omnigent.inner.sandbox import ReachableRoot

_IO_REPARSE_TAG_MOUNT_POINT = 0xA0000003
# O_NONBLOCK keeps opening a POSIX FIFO from blocking; Windows has no such flag.
_NONBLOCKING_READ = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)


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
    """``os.walk`` that never enters a link; on Windows a junction is listed as a file."""
    if IS_WINDOWS:
        from omnigent.windows_reparse import resolved_walk

        return resolved_walk(start)
    return os.walk(start)


def open_read(path: Path, posix_flags: int = _NONBLOCKING_READ) -> int:
    if IS_WINDOWS:
        from omnigent.windows_reparse import GENERIC_READ, open_resolved

        return open_resolved(path, GENERIC_READ)
    return os.open(path, posix_flags)


def download_target(path: str, resolved: Path, root: Path) -> str:
    """Return the name the OS helper opens for a relative download, never through a link."""
    if IS_WINDOWS:
        return str(resolved.relative_to(root)) if resolved.is_relative_to(root) else str(resolved)
    from omnigent.runner.environment_filesystem import _validate_path

    return _validate_path(path) or "."


def unconfined_root(absolute_path: str) -> ReachableRoot:
    """Return the root an unconfined environment has: on Windows the path's drive or share."""
    from omnigent.inner.sandbox import ReachableRoot

    return ReachableRoot(
        path=Path((IS_WINDOWS and Path(absolute_path).anchor) or os.sep),
        access="write",
        origin="unconfined",
        kind="tree",
    )


def replace(source: Path | str, target: Path) -> None:
    """``os.replace`` that waits a moment while a scanner has a file open on Windows."""
    from omnigent.windows_file_locks import wrap_retry_on_sharing_violation
    from omnigent.windows_resolve import PUBLISH_ATTEMPTS

    wrap_retry_on_sharing_violation(os.replace, attempts=PUBLISH_ATTEMPTS)(source, target)


def replace_directory(source: Path, target: Path) -> None:
    """Move a directory, waiting out a file a concurrent write holds open on Windows.

    Windows refuses to rename a directory while any file under it is open, so a delete
    racing a write into it briefly gets ``PermissionError``; POSIX renames at once.
    """
    if IS_WINDOWS:
        from omnigent.windows_file_locks import replace_with_retry

        replace_with_retry(str(source), target)
    else:
        os.replace(source, target)
