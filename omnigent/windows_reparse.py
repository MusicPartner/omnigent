"""Link detection that also sees NTFS junctions and other reparse points."""

from __future__ import annotations

import os
from pathlib import Path

_FILE_ATTRIBUTE_REPARSE_POINT = 0x400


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
    return bool(getattr(info, "st_file_attributes", 0) & _FILE_ATTRIBUTE_REPARSE_POINT)
