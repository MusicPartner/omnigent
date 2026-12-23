"""Filesystem calls for validated paths, using no-follow handles on Windows.

The one adapter behind the upstream files that read, list, search or move inside a
workspace: each calls the function here in place of its ``os`` or ``Path`` call.
"""

from __future__ import annotations

import contextlib
import errno
import functools
import os
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from stat import S_ISDIR
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, BinaryIO, ParamSpec, TypeVar

from omnigent._platform import IS_WINDOWS

if TYPE_CHECKING:
    from omnigent.inner.sandbox import ReachableRoot

_P = ParamSpec("_P")
_T = TypeVar("_T")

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


@contextlib.contextmanager
def _held_beneath(folder: Path, root: Path) -> Iterator[int]:
    """Hold *root*, which may be a link, and *folder* below it, with no link on the way.

    Yields the Windows fd of *folder*. A folder swapped for a link is no folder any more.
    """
    from omnigent.windows_reparse import LinkComponentError, hold_beneath

    try:
        with hold_beneath(root, folder.relative_to(root).parts) as held:
            yield held
    except LinkComponentError as exc:
        raise NotADirectoryError(errno.ENOTDIR, os.strerror(errno.ENOTDIR), str(folder)) from exc


def _waits_for_a_scanner(call: Callable[_P, _T]) -> Callable[_P, _T]:
    """Try *call* again for a moment while another handle on Windows is in its way."""

    @functools.wraps(call)
    def waiting(*args: _P.args, **kwargs: _P.kwargs) -> _T:
        from omnigent.windows_file_locks import wrap_retry_on_sharing_violation
        from omnigent.windows_resolve import PUBLISH_ATTEMPTS

        return wrap_retry_on_sharing_violation(call, attempts=PUBLISH_ATTEMPTS)(*args, **kwargs)

    return waiting


@_waits_for_a_scanner
def open_file(path: Path, root: Path) -> BinaryIO:
    """Open *path* for reading, with no link between *root* and it on Windows."""
    if not IS_WINDOWS:
        return path.open("rb")
    from omnigent.windows_reparse import (
        GENERIC_READ,
        LinkComponentError,
        is_reparse_stat,
        open_beneath,
    )

    with _held_beneath(path.parent, root) as folder:
        fd = open_beneath(folder, path.name, GENERIC_READ, wait_for_oplock=False)
        try:
            info = os.fstat(fd)
            if is_reparse_stat(info):
                raise LinkComponentError(path.name)
            if S_ISDIR(info.st_mode):
                raise IsADirectoryError(errno.EISDIR, os.strerror(errno.EISDIR), str(path))
            return os.fdopen(fd, "rb")
        except BaseException:
            os.close(fd)
            raise


@_waits_for_a_scanner
def scandir(path: Path, root: Path) -> contextlib.AbstractContextManager[Iterable[Any]]:
    """``os.scandir`` for the entries' names, with no link from *root* to *path* on Windows."""
    if not IS_WINDOWS:
        return os.scandir(path)
    from omnigent.windows_reparse import (
        FILE_LIST_DIRECTORY,
        FILE_READ_ATTRIBUTES,
        SHARE_ALL,
        list_directory,
        open_beneath,
    )

    with _held_beneath(path, root) as folder:
        access = FILE_LIST_DIRECTORY | FILE_READ_ATTRIBUTES
        listing = open_beneath(folder, "", access, share=SHARE_ALL)
        try:
            names = list_directory(listing)
        finally:
            os.close(listing)
    return contextlib.nullcontext([SimpleNamespace(name=name) for name in names])


@_waits_for_a_scanner
def mkdir(path: Path, root: Path) -> None:
    """Make the folder *path* unless it exists, with no link from *root* to it on Windows."""
    if not IS_WINDOWS:
        path.mkdir(exist_ok=True)
        return
    from omnigent.windows_reparse import (
        FILE_READ_ATTRIBUTES,
        LinkComponentError,
        is_reparse_stat,
        open_beneath,
    )

    with _held_beneath(path.parent, root) as folder:
        fd = open_beneath(folder, path.name, FILE_READ_ATTRIBUTES, create_directory=True)
        try:
            if is_reparse_stat(os.fstat(fd)):
                raise LinkComponentError(path.name)
        finally:
            os.close(fd)


@_waits_for_a_scanner
def link(source: str, target: Path, root: Path) -> None:
    """``os.link`` with no link between *root* and *target* on Windows."""
    if not IS_WINDOWS:
        os.link(source, target)
        return
    from omnigent.windows_reparse import FILE_WRITE_ATTRIBUTES, link_beneath, open_handle

    with _held_beneath(target.parent, root) as folder:
        fd = open_handle(Path(source), FILE_WRITE_ATTRIBUTES)
        try:
            link_beneath(fd, folder, target.name)
        finally:
            os.close(fd)


def _replace(
    source: Path, target: Path, *, source_root: Path | None = None, target_root: Path | None = None
) -> None:
    """``os.replace`` with no link between a root and its path on Windows.

    A path without a root is taken as it is up to the folder it is in.
    """
    if not IS_WINDOWS:
        os.replace(source, target)
        return
    from omnigent.windows_reparse import (
        DELETE,
        FILE_READ_ATTRIBUTES,
        SHARE_ALL,
        open_beneath,
        rename_beneath,
    )

    access = DELETE | FILE_READ_ATTRIBUTES
    with (
        _held_beneath(source.parent, source_root or source.parent) as source_folder,
        _held_beneath(target.parent, target_root or target.parent) as target_folder,
    ):
        fd = open_beneath(
            source_folder, source.name, access, share=SHARE_ALL, wait_for_oplock=False
        )
        try:
            rename_beneath(fd, target_folder, target.name)
        finally:
            os.close(fd)


replace = _waits_for_a_scanner(_replace)


def replace_directory(source: Path, target: Path) -> None:
    """Move a directory, waiting out a file a concurrent write holds open on Windows.

    Windows refuses to rename a directory while any file under it is open, so a delete
    racing a write into it briefly gets ``PermissionError``; POSIX renames at once.
    """
    from omnigent.windows_file_locks import wrap_retry_on_sharing_violation

    wrap_retry_on_sharing_violation(_replace)(source, target)
