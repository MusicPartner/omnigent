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
_UINT64_MASK = 2**64 - 1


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
    return _replaced(found, mode=mode, inode=found.st_ino)


def _replaced(found: os.stat_result, *, mode: int, inode: int) -> os.stat_result:
    names = [name for name in dir(found) if name.startswith("st_")]
    extra = {name: getattr(found, name) for name in names}
    for name in ("st_mode", "st_ino", "st_dev", "st_nlink", "st_uid", "st_gid", "st_size"):
        extra.pop(name, None)
    return os.stat_result((mode, inode, *tuple(found)[2:_SEQUENCE_FIELDS]), extra)


def wrap_lstat_beneath(
    original: Callable[[Path, str], os.stat_result | None],
) -> Callable[[Path, str], os.stat_result | None]:
    """``lstat_beneath`` that refuses a junction where POSIX refuses a symlink.

    No component below ``root`` may be a link, and a junction leaf is reported
    as a link. Each lookup is relative to its held parent.
    """

    @functools.wraps(original)
    def lstat_beneath(root: Path, rel: str) -> os.stat_result | None:
        from omnigent.windows_reparse import is_plain_name, is_reparse_stat, resolved_stat

        if not all(is_plain_name(part) for part in rel.split("/")):
            return None
        try:
            leaf = resolved_stat(root / rel, allow_link=True)
        except OSError:
            return None
        return as_link(leaf) if is_reparse_stat(leaf) else leaf

    return lstat_beneath


def wrap_listed_lstat_beneath(
    original: Callable[[Path, str], os.stat_result | None],
) -> Callable[[Path, str], os.stat_result | None]:
    """:func:`wrap_lstat_beneath` for the change list, whose message holds a 64-bit file id.

    ReFS (Dev Drive) ids have 128 bits, so both halves are folded into one.
    """
    lookup = wrap_lstat_beneath(original)

    @functools.wraps(original)
    def lstat_beneath(root: Path, rel: str) -> os.stat_result | None:
        found = lookup(root, rel)
        if found is None or found.st_ino <= _UINT64_MASK:
            return found
        inode = (found.st_ino >> 64) ^ (found.st_ino & _UINT64_MASK)
        return _replaced(found, mode=found.st_mode, inode=inode)

    return lstat_beneath
