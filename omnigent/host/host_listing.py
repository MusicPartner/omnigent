"""Helpers for host directory listing path handling and junction probing."""

from __future__ import annotations

import dataclasses
import functools
import os
from collections.abc import Callable
from typing import Any, cast

from omnigent._platform import IS_WINDOWS


def is_untraversable_junction(path: str) -> bool:
    """True when a Windows junction exists but cannot be traversed.

    Windows can expose compatibility junctions that list but deny traversal.
    """
    if not os.path.isjunction(path):
        return False
    try:
        with os.scandir(path):
            return False
    except OSError:
        return True


def host_native_path(path: str) -> str:
    """Normalize a path to host-native spelling, drive included on Windows.

    DirEntry paths can mix separators when input used URL-style slashes, and a listing of
    a rooted path without a drive on Windows yields paths without the drive letter.
    """
    native = os.path.abspath(path)
    drive, rest = os.path.splitdrive(native)
    # One spelling per drive (``D:`` not ``d:``) so recents and breadcrumbs match.
    return drive.upper() + rest if len(drive) == 2 else native


# A browser asking for "/" on a Windows host gets the drives, so every drive is reachable.
_DRIVE_LIST_PATHS = frozenset({"/", "\\"})


def wrap_handle_list_dir(module: Any, original: Callable[..., Any]) -> Callable[..., Any]:
    """List the host's drives for the virtual root ``/`` on Windows."""

    @functools.wraps(original)
    def handle_list_dir(self: Any, frame: Any) -> Any:
        if not IS_WINDOWS:
            return original(self, frame)
        if frame.path.strip() not in _DRIVE_LIST_PATHS:
            return original(self, _native_request(frame))
        # Windows-only in the os module, so not in the type stubs other platforms use.
        list_drives = cast(Callable[[], list[str]], vars(os)["listdrives"])
        entries = [
            module.HostListDirEntry(
                name=drive, path=drive, type="directory", bytes=None, modified_at=0
            )
            for drive in list_drives()
            if os.path.isdir(drive)  # skips drives with no media
        ]
        return module._paginate_list_dir(
            entries=entries,
            request_id=frame.request_id,
            limit=frame.limit,
            after=frame.after,
            before=frame.before,
        )

    return handle_list_dir


def _native_request(frame: Any) -> Any:
    """Ask for the host-native spelling, so every listed entry path comes back native."""
    try:
        expanded = os.path.expanduser(frame.path)
    except (TypeError, ValueError):
        return frame  # the upstream handler reports the expansion failure
    return dataclasses.replace(frame, path=host_native_path(expanded)) if expanded else frame


def wrap_paginate_list_dir(original: Callable[..., Any]) -> Callable[..., Any]:
    """Leave out directories that are junctions Windows lists but refuses to open.

    Filtering before the page is cut keeps page sizes and cursors right.
    """

    @functools.wraps(original)
    def paginate_list_dir(*, entries: list[Any], **page: Any) -> Any:
        kept = [
            entry
            for entry in entries
            if entry.type != "directory" or not is_untraversable_junction(entry.path)
        ]
        return original(entries=kept, **page)

    return paginate_list_dir
