"""Link detection that also sees NTFS junctions and other reparse points.

Also the handle primitives Windows walkers use where POSIX code relies on
``dir_fd`` and ``O_NOFOLLOW``: :func:`open_handle` opens an entry itself, never a
link's target, and :func:`hold_directories` keeps every directory of a path open
without sharing delete access, so none of them can be renamed, deleted or
replaced until the walk finishes.
"""

from __future__ import annotations

import contextlib
import ctypes
import errno
import os
import stat
from collections.abc import Iterator, Sequence
from pathlib import Path

_FILE_ATTRIBUTE_REPARSE_POINT = 0x400

FILE_TRAVERSE = 0x20
FILE_READ_ATTRIBUTES = 0x80
GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
DELETE = 0x00010000
SHARE_READ_WRITE = 0x3
SHARE_ALL = 0x7  # read | write | delete
CREATE_NEW = 1
OPEN_EXISTING = 3
FILE_ATTRIBUTE_NORMAL = 0x80
FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000
FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
_INVALID_HANDLE = ctypes.c_void_p(-1).value


class LinkComponentError(OSError):
    """A directory component of a walked path is a link, junction or other reparse point."""

    def __init__(self, component: str) -> None:
        super().__init__(errno.ELOOP, "path component is a link or reparse point", component)
        self.component = component


def is_link_or_reparse(entry: Path | os.DirEntry[str]) -> bool:
    """Return whether ``entry`` is a symlink, junction or other reparse point.

    ``is_symlink()`` misses NTFS directory junctions, which redirect a
    containment walk outside its root just like a symlink. Unreadable entries
    count as links so containment checks fail closed.
    """
    try:
        if entry.is_symlink() or entry.is_junction():
            return True
        info = entry.lstat() if isinstance(entry, Path) else entry.stat(follow_symlinks=False)
    except OSError:
        return True
    return is_reparse_stat(info)


def is_reparse_stat(info: os.stat_result) -> bool:
    """Return whether an ``lstat``/``fstat`` result describes a reparse point."""
    return bool(getattr(info, "st_file_attributes", 0) & _FILE_ATTRIBUTE_REPARSE_POINT)


def kernel32() -> ctypes.WinDLL:  # type: ignore[name-defined]
    """Return ``kernel32`` loaded so ``ctypes.get_last_error`` reports its failures."""
    return ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]


def create_file_fd(path: Path, access: int, share: int, disposition: int, flags: int) -> int:
    """Call ``CreateFileW`` and return the handle as a C runtime fd (closed by ``os.close``).

    :param path: Entry to open or create.
    :param access: Desired access, e.g. ``DELETE | FILE_READ_ATTRIBUTES``.
    :param share: Share mode; leave out ``FILE_SHARE_DELETE`` to pin the entry's name.
    :param disposition: ``OPEN_EXISTING`` or ``CREATE_NEW``.
    :param flags: Attributes and flags, e.g. ``FILE_FLAG_OPEN_REPARSE_POINT``.
    :raises OSError: With the Windows error mapped to ``errno``.
    """
    import msvcrt
    from ctypes import wintypes

    kernel = kernel32()
    kernel.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    kernel.CreateFileW.restype = wintypes.HANDLE
    handle = kernel.CreateFileW(str(path), access, share, None, disposition, flags, None)
    if handle in (None, _INVALID_HANDLE):
        error = ctypes.WinError(ctypes.get_last_error())  # type: ignore[attr-defined]
        error.filename = str(path)
        raise error
    fd_flags = (os.O_WRONLY if access & GENERIC_WRITE else os.O_RDONLY) | os.O_BINARY  # type: ignore[attr-defined]
    return msvcrt.open_osfhandle(handle, fd_flags)  # type: ignore[attr-defined]


def open_handle(path: Path, access: int, *, follow: bool = False) -> int:
    """Open an existing file or directory as an fd that pins its name.

    The share mode leaves out delete access, so while the fd is open nobody can
    rename or delete the entry; a directory above an open entry cannot be renamed
    either. Windows skips share checks for an attribute-only open, so *access*
    must carry a data right such as ``FILE_TRAVERSE``, ``DELETE`` or ``GENERIC_READ``.
    Unless *follow*, a link or junction is opened itself, not its target.

    :param path: Entry to open.
    :param access: Desired access; include ``FILE_READ_ATTRIBUTES`` to ``os.fstat`` it.
    :param follow: Open what a link points to instead of the link.
    :raises OSError: When the entry is missing or cannot be opened.
    """
    flags = FILE_FLAG_BACKUP_SEMANTICS | (0 if follow else FILE_FLAG_OPEN_REPARSE_POINT)
    return create_file_fd(path, access, SHARE_READ_WRITE, OPEN_EXISTING, flags)


@contextlib.contextmanager
def hold_directories(base: Path, parts: Sequence[str], *, follow_base: bool) -> Iterator[Path]:
    """Hold *base* and each directory down *parts* open; yield the last one's path.

    While the context is open the yielded path names the directories that were
    checked: each is pinned by :func:`open_handle`, so none can be swapped.

    :param base: Trusted starting directory, e.g. a resolved write grant.
    :param parts: Components from *base* down, e.g. ``("src", "pkg")``.
    :param follow_base: Whether *base* itself may be a link to a directory.
    :raises LinkComponentError: When a component is a link, junction or other reparse point.
    :raises NotADirectoryError: When a component is not a directory.
    :raises OSError: When a component is missing or cannot be opened.
    """
    with contextlib.ExitStack() as stack:
        path = base
        for depth, part in enumerate(("", *parts)):
            if depth:
                path /= part
            follow = follow_base and not depth
            fd = open_handle(path, FILE_TRAVERSE | FILE_READ_ATTRIBUTES, follow=follow)
            stack.callback(os.close, fd)
            info = os.fstat(fd)
            if is_reparse_stat(info):
                raise LinkComponentError(part or path.name)
            if not stat.S_ISDIR(info.st_mode):
                raise NotADirectoryError(errno.ENOTDIR, os.strerror(errno.ENOTDIR), str(path))
        yield path
