"""Claude debug-log capture file operations on Windows.

The upstream capture opens the bridge directory with ``O_DIRECTORY``,
``O_NOFOLLOW`` and ``dir_fd`` and checks POSIX owners, none of which exist
here. This leaf keeps the same guarantees with NTFS primitives: the directory
is not a link, junction or other reparse point and carries an owner-only ACL;
files open with ``FILE_FLAG_OPEN_REPARSE_POINT`` so a link is never followed,
then must be plain single-name regular files. Handles share delete access so
Claude can rotate the log while the follower keeps it open. The "directory
handle" is the resolved directory ``Path``.
"""

from __future__ import annotations

import ctypes
import os
import stat
from ctypes import wintypes
from pathlib import Path
from types import ModuleType
from typing import Any

from omnigent.inner.claude_sdk_key_file import _WindowsOwnerAcl
from omnigent.inner.windows_private_path import protect_private_path
from omnigent.native.windows_mux_shim import _ModuleProxy
from omnigent.windows_reparse import is_link_or_reparse

_POSIX_ONLY_FLAGS = ("O_DIRECTORY", "O_NOFOLLOW", "O_NONBLOCK")

_FILE_ATTRIBUTE_REPARSE_POINT = 0x400
_GENERIC_READ = 0x80000000
_GENERIC_WRITE = 0x40000000
_SHARE_ALL = 0x7  # read | write | delete
_CREATE_NEW = 1
_OPEN_EXISTING = 3
_FILE_ATTRIBUTE_NORMAL = 0x80
_OPEN_REPARSE_POINT = 0x00200000
_INVALID_HANDLE = ctypes.c_void_p(-1).value


def open_directory(path: Path) -> Path:
    """Return *path* once it is a real, owner-only directory (not a link or junction).

    :raises OSError: When *path* is a reparse point, not a directory, or its ACL
        is not owner-only.
    """
    os.lstat(path)
    if is_link_or_reparse(path):
        raise OSError(f"Diagnostic directory {path.name} is a link or reparse point")
    if not path.is_dir():
        raise OSError(f"Diagnostic directory {path.name} is not a directory")
    _WindowsOwnerAcl().verify(path, directory=True)
    return path


def prepare_directory(path: Path) -> None:
    """Give an existing capture directory an owner-only ACL, refusing links first."""
    if is_link_or_reparse(path):
        raise OSError(f"Diagnostic directory {path.name} is a link or reparse point")
    protect_private_path(path, directory=True)


def _create_file_handle(path: Path, *, write: bool) -> int:
    """Open or create *path* without following a link; return a C runtime fd."""
    import msvcrt

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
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
    handle = kernel.CreateFileW(
        str(path),
        _GENERIC_WRITE if write else _GENERIC_READ,
        _SHARE_ALL,
        None,
        _CREATE_NEW if write else _OPEN_EXISTING,
        _FILE_ATTRIBUTE_NORMAL | _OPEN_REPARSE_POINT,
        None,
    )
    if handle in (None, _INVALID_HANDLE):
        raise ctypes.WinError(ctypes.get_last_error())  # type: ignore[attr-defined]
    flags = (os.O_WRONLY if write else os.O_RDONLY) | os.O_BINARY  # type: ignore[attr-defined]
    return msvcrt.open_osfhandle(handle, flags)  # type: ignore[attr-defined]


def open_file(directory: Path, filename: str) -> int:
    """Open a plain, single-name regular file in *directory* for reading.

    :raises FileNotFoundError: When the file does not exist.
    :raises OSError: When it is a link, reparse point, or not an ordinary file.
    """
    path = directory / filename
    os.lstat(path)
    fd = _create_file_handle(path, write=False)
    info = os.fstat(fd)
    attributes = getattr(info, "st_file_attributes", 0)
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_nlink != 1
        or attributes & _FILE_ATTRIBUTE_REPARSE_POINT
    ):
        os.close(fd)
        raise OSError("Diagnostic input is not an owned regular file")
    return fd


def create_file(directory: Path, filename: str) -> int:
    """Create an empty owner-only file and return a write fd for it.

    :raises OSError: When the name already exists, even as a link.
    """
    path = directory / filename
    fd = _create_file_handle(path, write=True)
    try:
        protect_private_path(path, directory=False)
    except BaseException:
        os.close(fd)
        raise
    return fd


def stat_entry(directory: Path, filename: str) -> os.stat_result:
    """Return ``lstat`` of an entry without following a link."""
    return os.lstat(directory / filename)


def unlink_entry(directory: Path, filename: str) -> None:
    """Remove an entry by name; a link is removed itself, never its target."""
    os.unlink(directory / filename)


def proxy_os(real_os: ModuleType) -> Any:
    """Return an ``os`` stand-in for the upstream capture code.

    The capture passes the directory handle from :func:`open_directory` (a ``Path``)
    as ``dir_fd``. Calls that carry a ``Path`` there use the link-safe helpers above,
    closing that handle does nothing, and the POSIX-only open flags read as ``0``.
    Every other call reaches the real module.
    """

    def open_(path: Any, flags: int, mode: int = 0o777, *, dir_fd: Any = None) -> int:
        if not isinstance(dir_fd, Path):
            return real_os.open(path, flags, mode, dir_fd=dir_fd)
        if flags & real_os.O_CREAT:
            return create_file(dir_fd, path)
        return open_file(dir_fd, path)

    def stat_(path: Any, *, dir_fd: Any = None, follow_symlinks: bool = True) -> os.stat_result:
        if isinstance(dir_fd, Path):
            return stat_entry(dir_fd, path)
        return real_os.stat(path, dir_fd=dir_fd, follow_symlinks=follow_symlinks)

    def unlink_(path: Any, *, dir_fd: Any = None) -> None:
        if isinstance(dir_fd, Path):
            unlink_entry(dir_fd, path)
        else:
            real_os.unlink(path, dir_fd=dir_fd)

    def close_(fd: Any) -> None:
        if not isinstance(fd, Path):
            real_os.close(fd)

    overrides: dict[str, Any] = {name: getattr(real_os, name, 0) for name in _POSIX_ONLY_FLAGS}
    overrides.update(open=open_, stat=stat_, unlink=unlink_, close=close_)
    return _ModuleProxy(real_os, overrides)
