"""Claude hook lifecycle evidence reads on Windows, where ``O_NOFOLLOW`` is missing.

The upstream reader opens with ``O_NOFOLLOW | O_NONBLOCK`` and checks the POSIX
owner, so on Windows every hook failed to record its evidence. The bridge
directory already carries an owner-only ACL; this reader keeps the remaining
guarantees: no links or reparse points, a regular file with one name, a bounded
read. Without ``O_NOFOLLOW`` the link check is an ``lstat`` before the open,
then the opened file must be the one that was checked.
"""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

_FILE_ATTRIBUTE_REPARSE_POINT = 0x400


def _plain_file(info: os.stat_result) -> bool:
    attributes = getattr(info, "st_file_attributes", 0)
    return (
        stat.S_ISREG(info.st_mode)
        and info.st_nlink == 1
        and not attributes & _FILE_ATTRIBUTE_REPARSE_POINT
    )


def read_lifecycle_record(path: Path, max_bytes: int) -> dict[str, object] | None:
    """Return the JSON record at *path*, ``None`` when missing; raise ``ValueError`` if unsafe.

    :param path: Lifecycle evidence file, e.g. ``bridge_dir / "lifecycle-<id>.json"``.
    :param max_bytes: Largest accepted file size.
    """
    try:
        checked = os.lstat(path)
    except FileNotFoundError:
        return None
    if not _plain_file(checked):
        raise ValueError("Lifecycle input is not an owned regular file")
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_BINARY", 0))
    try:
        opened = os.fstat(fd)
        if not _plain_file(opened) or (opened.st_dev, opened.st_ino) != (
            checked.st_dev,
            checked.st_ino,
        ):
            raise ValueError("Lifecycle input changed while it was opened")
        raw = os.read(fd, max_bytes + 1)
    finally:
        os.close(fd)
    if len(raw) > max_bytes:
        raise ValueError("Lifecycle input exceeds its size limit")
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError("Lifecycle input is not a record")
    return value
