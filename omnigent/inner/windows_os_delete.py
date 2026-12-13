"""No-follow deletes for the OS environment on Windows, where ``dir_fd`` is missing.

Upstream ``os_env._delete_beneath`` reopens each directory with ``dir_fd`` and
``O_NOFOLLOW`` and refuses platforms without them, so every delete through the
session environment failed on Windows. This leaf keeps the same guarantee with
handle-relative opens: each component and the entry are looked up in the parent
directory's handle, never by path, so a parent swapped or turned into a junction
after its check cannot redirect the delete, and a component that is a link,
junction or other reparse point is refused. The entry is classified and removed
through its own handle, so a leaf link or junction goes and its target stays. A
recursive delete lists each directory through its handle and removes a nested
link as the link.
"""

from __future__ import annotations

import ctypes
import functools
import os
import stat
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from omnigent.windows_reparse import (
    DELETE,
    FILE_LIST_DIRECTORY,
    FILE_READ_ATTRIBUTES,
    SHARE_ALL,
    AliasedNameError,
    LinkComponentError,
    hold_directories,
    is_plain_name,
    kernel32,
    list_directory,
    open_beneath,
    reparse_tag,
)

_OpResult = dict[str, Any]

_FILE_DISPOSITION_INFO = 4
_FILE_DISPOSITION_INFO_EX = 21
# FILE_DISPOSITION_FLAG_DELETE | _POSIX_SEMANTICS | _IGNORE_READONLY_ATTRIBUTE: the name
# goes at once, as with unlink, and a read-only file is removed like any other.
_DISPOSITION_FLAGS = 0x1 | 0x2 | 0x10
# Filesystems without the extended disposition (FAT, some network shares) answer these.
_EX_UNSUPPORTED = (1, 50, 87)  # invalid function, not supported, invalid parameter
# IO_REPARSE_TAG_SYMLINK and IO_REPARSE_TAG_MOUNT_POINT (junction); the stat module
# defines them only on Windows, and the patch imports this leaf everywhere.
_LINK_TAGS = (0xA000000C, 0xA0000003)


def _remove_by_handle(fd: int) -> None:
    """Mark the entry *fd* holds for deletion; it goes when the last handle closes.

    :raises OSError: With ``ENOTEMPTY`` for a non-empty directory, or the mapped error.
    """
    import msvcrt
    from ctypes import wintypes

    set_info = kernel32().SetFileInformationByHandle
    set_info.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    set_info.restype = wintypes.BOOL
    handle = msvcrt.get_osfhandle(fd)  # type: ignore[attr-defined]
    flags = wintypes.DWORD(_DISPOSITION_FLAGS)
    if set_info(handle, _FILE_DISPOSITION_INFO_EX, ctypes.byref(flags), ctypes.sizeof(flags)):
        return
    error = ctypes.get_last_error()  # type: ignore[attr-defined]
    if error in _EX_UNSUPPORTED:
        delete = ctypes.c_ubyte(1)
        if set_info(handle, _FILE_DISPOSITION_INFO, ctypes.byref(delete), 1):
            return
        error = ctypes.get_last_error()  # type: ignore[attr-defined]
    raise ctypes.WinError(error)  # type: ignore[attr-defined]


def _delete_contents(directory: int) -> None:
    """Remove every entry of the directory *directory* holds, never following a link.

    :raises OSError: When an entry cannot be removed.
    """
    access = FILE_LIST_DIRECTORY | FILE_READ_ATTRIBUTES
    listing = open_beneath(directory, "", access, share=SHARE_ALL)
    try:
        names = list_directory(listing)
    finally:
        os.close(listing)
    for child in names:
        _delete_entry(directory, child, recursive=True)


def _delete_entry(parent: int, name: str, *, recursive: bool) -> _OpResult:
    """Remove *name* from the directory *parent* holds, without following it.

    :param parent: fd of the entry's parent directory.
    :param name: The entry's name as stored, e.g. ``"main.py"``.
    :param recursive: Also remove a plain directory's contents.
    :returns: The delete result in ``os_env._delete_impl``'s shape.
    :raises OSError: When the entry or part of its contents cannot be removed.
    """
    fd = open_beneath(parent, name, DELETE | FILE_READ_ATTRIBUTES)
    try:
        info = os.fstat(fd)
        tag = reparse_tag(fd)
        if recursive and stat.S_ISDIR(info.st_mode) and not tag:
            _delete_contents(fd)
        _remove_by_handle(fd)
    finally:
        os.close(fd)
    if tag in _LINK_TAGS:
        entry_type = "symlink"
    elif stat.S_ISDIR(info.st_mode):
        entry_type = "directory"
    elif stat.S_ISREG(info.st_mode):
        entry_type = "file"
    else:
        entry_type = "other"
    return {
        "deleted": True,
        "type": entry_type,
        "bytes_deleted": info.st_size if entry_type == "file" else None,
    }


def delete_beneath(base: Path, parts: Sequence[str], name: str, *, recursive: bool) -> _OpResult:
    """Remove *name* inside *base*/*parts*, refusing any linked component (Windows form).

    Same contract as upstream ``os_env._delete_beneath``.

    :param base: Trusted directory to open by path, e.g. the resolved environment root.
    :param parts: Components from *base* to the entry's parent, e.g. ``("src",)``.
    :param name: The entry's final component, e.g. ``"main.py"``.
    :param recursive: Also remove a directory's contents.
    :returns: The delete result in ``os_env._delete_impl``'s shape.
    :raises OSError: When a component or the entry cannot be removed.
    """
    rewritten = [part for part in (*parts, name) if not is_plain_name(part)]
    if rewritten:
        reason = "is a name Windows would rewrite or read as a stream"
        return {"error": f"{rewritten[0]!r} {reason}", "code": "invalid_path"}
    try:
        with hold_directories(base, parts, follow_base=True) as parent:
            return _delete_entry(parent, name, recursive=recursive)
    except LinkComponentError as exc:
        which = repr(exc.component) if exc.component else "A directory on the path"
        return {
            "error": f"{which} became a link or junction during the delete",
            "code": "invalid_path",
        }
    except AliasedNameError as exc:
        if exc.stored is None:
            error = f"{exc.filename!r} was renamed during the delete"
        else:
            error = f"{exc.filename!r} is another name for {exc.stored!r}; use the stored name"
        return {"error": error, "code": "invalid_path"}


def wrap_delete_beneath(original: Callable[..., _OpResult]) -> Callable[..., _OpResult]:
    """Route ``os_env._delete_beneath`` to :func:`delete_beneath` on Windows."""

    @functools.wraps(original)
    def wrapper(base: Path, parts: Sequence[str], name: str, *, recursive: bool) -> _OpResult:
        from omnigent._platform import IS_WINDOWS

        if IS_WINDOWS:
            return delete_beneath(base, parts, name, recursive=recursive)
        return original(base, parts, name, recursive=recursive)

    return wrapper
