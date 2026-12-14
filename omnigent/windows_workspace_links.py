"""Windows links in the workspace: junctions count as links, as symlinks do.

POSIX hosts refuse to pass through a symlink when they search, list, read or
stat the workspace, because every component is opened with ``O_NOFOLLOW``.
Windows has no such open, and ``lstat`` reports a directory junction as a
plain directory, so a junction to a folder outside the workspace was searched
and read as if it were inside. Here a reparse point that names another
location (a symlink or a junction) is a link wherever a POSIX host would see
a symlink.
"""

from __future__ import annotations

import functools
import os
import stat
from collections.abc import Callable
from pathlib import Path

# Set in a reparse tag that names another location (IsReparseTagNameSurrogate):
# symlinks and junctions, not placeholders such as cloud files.
_NAME_SURROGATE = 0x2000_0000
_SEQUENCE_FIELDS = os.stat_result.n_sequence_fields


def is_link(found: os.stat_result) -> bool:
    """Whether an ``lstat`` result is a symlink or a junction."""
    if stat.S_ISLNK(found.st_mode):
        return True
    attributes = getattr(found, "st_file_attributes", 0)
    tag = getattr(found, "st_reparse_tag", 0)
    return bool(attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT and tag & _NAME_SURROGATE)


def as_link(found: os.stat_result) -> os.stat_result:
    """``found`` with a symlink's mode, so a junction reads as the link it is."""
    if stat.S_ISLNK(found.st_mode):
        return found
    mode = stat.S_IFLNK | stat.S_IMODE(found.st_mode)
    names = [name for name in dir(found) if name.startswith("st_")]
    extra = {name: getattr(found, name) for name in names}
    for name in ("st_mode", "st_ino", "st_dev", "st_nlink", "st_uid", "st_gid", "st_size"):
        extra.pop(name, None)
    return os.stat_result((mode, *tuple(found)[1:_SEQUENCE_FIELDS]), extra)


def wrap_lstat_beneath(
    original: Callable[[Path, str], os.stat_result | None],
) -> Callable[[Path, str], os.stat_result | None]:
    """``lstat_beneath`` that refuses a junction where POSIX refuses a symlink.

    No component below ``root`` may be a link, and a junction leaf is reported
    as a link. Like the upstream fallback for hosts without ``dir_fd`` opens,
    this checks the path before it is used; it does not hold it open.
    """

    @functools.wraps(original)
    def lstat_beneath(root: Path, rel: str) -> os.stat_result | None:
        current = Path(root)
        for part in rel.split("/")[:-1]:
            current = current / part
            try:
                found = os.lstat(current)
            except OSError:
                return None
            if is_link(found) or not stat.S_ISDIR(found.st_mode):
                return None
        leaf = original(root, rel)
        return as_link(leaf) if leaf is not None and is_link(leaf) else leaf

    return lstat_beneath
