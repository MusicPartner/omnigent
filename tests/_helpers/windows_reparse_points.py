"""Windows reparse-point fixtures for no-follow walk tests."""

from __future__ import annotations

import contextlib
import ctypes
import os
import struct
import sys
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path

import pytest


def link_directory(link: Path, target: Path) -> None:
    """Link *link* to the folder *target*; on Windows a junction, which needs no right."""
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)


def convert_to_junction(directory: Path, target: Path) -> None:
    """Turn the empty *directory* into a junction to *target* in place.

    This is what an attacker racing a walk does: the handle carries only
    ``FILE_WRITE_ATTRIBUTES``, so Windows skips share checks and handles the
    walk holds on *directory* do not stop the conversion.

    :param directory: Existing empty directory, e.g. ``<workspace>/a``.
    :param target: Directory the junction should point to, e.g. ``<tmp>/outside``.
    :raises OSError: When the conversion fails.
    """
    import msvcrt
    from ctypes import wintypes

    from omnigent import windows_reparse

    substitute = f"\\??\\{target}"
    printed = str(target)
    names = (substitute + "\0" + printed + "\0").encode("utf-16-le")
    data = struct.pack("<HHHH", 0, len(substitute) * 2, len(substitute) * 2 + 2, len(printed) * 2)
    data += names
    buffer = struct.pack("<IHH", 0xA0000003, len(data), 0) + data
    flags = (
        windows_reparse.FILE_FLAG_BACKUP_SEMANTICS | windows_reparse.FILE_FLAG_OPEN_REPARSE_POINT
    )
    fd = windows_reparse.create_file_fd(
        directory, 0x100, windows_reparse.SHARE_ALL, windows_reparse.OPEN_EXISTING, flags
    )
    try:
        returned = wintypes.DWORD()
        ok = windows_reparse.kernel32().DeviceIoControl(
            wintypes.HANDLE(msvcrt.get_osfhandle(fd)),  # type: ignore[attr-defined]
            0x000900A4,  # FSCTL_SET_REPARSE_POINT
            buffer,
            len(buffer),
            None,
            0,
            ctypes.byref(returned),
            None,
        )
        if not ok:
            raise ctypes.WinError(ctypes.get_last_error())  # type: ignore[attr-defined]
    finally:
        os.close(fd)


def short_name(path: Path) -> str:
    """Return the 8.3 short name of *path*'s last component, or its own name when it has none.

    :param path: Existing file or directory, e.g. ``<workspace>/longfilename.txt``.
    """
    from ctypes import wintypes

    from omnigent import windows_reparse

    get_short = windows_reparse.kernel32().GetShortPathNameW
    get_short.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
    get_short.restype = wintypes.DWORD
    buffer = ctypes.create_unicode_buffer(32768)
    if not get_short(str(path), buffer, len(buffer)):
        raise ctypes.WinError(ctypes.get_last_error())  # type: ignore[attr-defined]
    return Path(buffer.value).name


def convert_after_hold(
    monkeypatch: pytest.MonkeyPatch, module: object, directory: Path, target: Path
) -> None:
    """Convert *directory* to a junction right after *module*'s walk has checked its parents.

    :param module: Module whose ``hold_directories`` the walk calls, e.g. the delete leaf.
    :param directory: Empty directory on the walked path, e.g. ``<workspace>/a``.
    :param target: Directory the junction should point to.
    """
    from omnigent.windows_reparse import hold_directories

    @contextlib.contextmanager
    def hold(base: Path, parts: Sequence[str], *, follow_base: bool) -> Iterator[object]:
        with hold_directories(base, parts, follow_base=follow_base) as held:
            convert_to_junction(directory, target)
            yield held

    monkeypatch.setattr(module, "hold_directories", hold)


def without_normalized_names(
    monkeypatch: pytest.MonkeyPatch, before_failing: Callable[[], None] | None = None
) -> None:
    """Make the normalized-name query fail as on SMB servers that do not answer it.

    :param before_failing: Called inside each query before it fails, e.g. to
        rename the entry between the open and the name check.
    """
    from omnigent import windows_reparse

    def unsupported(fd: int) -> str:
        if before_failing is not None:
            before_failing()
        raise OSError(None, "The request is not supported.", None, 50)  # ERROR_NOT_SUPPORTED

    monkeypatch.setattr(windows_reparse, "_stored_name", unsupported)
