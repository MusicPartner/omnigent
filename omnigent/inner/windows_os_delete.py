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

import dataclasses
import functools
import os
import stat
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from omnigent.windows_reparse import (
    FILE_LIST_DIRECTORY,
    FILE_READ_ATTRIBUTES,
    SHARE_ALL,
    AliasedNameError,
    LinkComponentError,
    delete_entry,
    hold_directories,
    is_plain_name,
    list_directory,
    open_beneath,
)

_OpResult = dict[str, Any]

# IO_REPARSE_TAG_SYMLINK and IO_REPARSE_TAG_MOUNT_POINT (junction); the stat module
# defines them only on Windows, and the patch imports this leaf everywhere.
_LINK_TAGS = (0xA000000C, 0xA0000003)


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
    info, tag = delete_entry(parent, name, contents=_delete_contents if recursive else None)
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


def wrap_environment_delete(original: Callable[..., Any]) -> Callable[..., Any]:
    """Send ``CallerProcessFilesystem.delete`` of a full Windows path to the confined delete.

    Upstream removes an absolute path with ``rm``, which the Windows shell does not have.
    Here only an entry inside the environment root is removed, by the same helper operation
    as a relative path; anything else is refused before it is touched.

    :raises InvalidPath: When the path is outside the environment root, or the root itself.
    """

    @functools.wraps(original)
    async def delete(self: Any, path: str, *, recursive: bool = False) -> Any:
        from omnigent._platform import IS_WINDOWS

        if not IS_WINDOWS or not self._absolute(path):
            return await original(self, path, recursive=recursive)
        from omnigent.entities.environment_filesystem import InvalidPath

        normal = Path(os.path.normpath(path))
        # Resolving would turn `src.` into `src`, a name that the caller did not give.
        if not all(is_plain_name(part) for part in normal.parts[1:]):
            raise InvalidPath(
                f"Cannot delete {path!r}: Windows would read a name in it differently"
            )
        # Only the parent is resolved: a link is removed itself, never its target.
        name = normal.name
        entry = Path(os.path.realpath(normal.parent), name)
        if not name or entry == self._root or not entry.is_relative_to(self._root):
            raise InvalidPath(f"Cannot delete {path!r}: it is not inside the session's workspace")
        relative = entry.relative_to(self._root).as_posix()
        result = await self._delete_in_workspace(relative, recursive=recursive)
        return dataclasses.replace(result, path=path)

    return delete
