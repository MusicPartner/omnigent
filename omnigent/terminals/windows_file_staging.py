"""Terminal file staging on Windows, where ``dir_fd`` and ``O_NOFOLLOW`` are missing.

Upstream ``file_staging`` refuses Windows because it walks with POSIX no-follow
descriptors. These replacements keep its layout, refusals and guarantees with
handle-relative opens: the anchor is opened itself, never a link's target; every
level, the file and each removed entry is looked up in its parent's handle; a
link, junction or other reparse point is refused on the way down and removed as
itself on the way out. Held directories are opened without delete sharing, so
none can be renamed or replaced while a write is in flight; an empty one turned
into a junction in place refuses every lookup through its handle, and a level
that holds an entry can't be turned into one, so the returned path names the
written file. Levels and files get a protected DACL for the user and SYSTEM
where POSIX uses ``0o700`` and ``0o600``.
"""

from __future__ import annotations

import contextlib
import functools
import os
import secrets
import stat
from collections.abc import Callable
from pathlib import Path
from typing import Any

from omnigent._platform import IS_WINDOWS
from omnigent.inner import windows_attachments as attachments
from omnigent.inner.windows_os_delete import _remove_by_handle
from omnigent.terminals import file_staging as upstream
from omnigent.terminals.file_staging import STAGING_DIRNAME, StagingArea, StagingRefused
from omnigent.windows_reparse import (
    DELETE,
    FILE_LIST_DIRECTORY,
    FILE_READ_ATTRIBUTES,
    FILE_TRAVERSE,
    GENERIC_WRITE,
    SHARE_ALL,
    is_reparse_stat,
    list_directory,
    open_beneath,
    open_handle,
    reparse_tag,
)

_READ_CONTROL = 0x20000
_LEVEL_ACCESS = FILE_LIST_DIRECTORY | _READ_CONTROL
# NtCreateFile dispositions: open an existing entry, or create one that must not exist.
_FILE_OPEN = 1
_FILE_CREATE = 2
# ERROR_FILE_EXISTS and ERROR_ALREADY_EXISTS.
_NAME_TAKEN = (80, 183)


def route(original: Callable[..., Any], windows: Callable[..., Any]) -> Callable[..., Any]:
    """Send an upstream staging function to its Windows form on Windows only."""

    @functools.wraps(original)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        return windows(*args, **kwargs) if IS_WINDOWS else original(*args, **kwargs)

    return wrapper


def staging_supported() -> bool:
    """Windows stages through the handle walk in this module."""
    return True


def _handle(fd: int) -> int:
    import msvcrt

    return msvcrt.get_osfhandle(fd)  # type: ignore[attr-defined,no-any-return]


def _relative_fd(
    parent: int, name: str, access: int, *, create: bool, directory: bool, write: bool = False
) -> int:
    """Open or exclusively create *name* below *parent* as an fd, never through a link.

    A created entry gets the owner-only DACL at creation, so it is never briefly shared.

    :param parent: fd of the held parent directory.
    :param name: One entry name, e.g. ``"shot one.png"``.
    :param access: Desired access, e.g. ``FILE_LIST_DIRECTORY | READ_CONTROL``.
    :param create: Create the entry, failing when the name is taken; else open it.
    :param directory: Whether the entry is a directory; the other kind is refused.
    :param write: Whether the fd is written to.
    :raises OSError: With the Windows error code as ``errno``.
    :raises ValueError: For a name Windows would rewrite, reserve or read as a stream.
    """
    import msvcrt

    kernel, security = attachments._windows()
    with contextlib.ExitStack() as stack:
        attributes = None
        if create:
            user = attachments._current_user(kernel, security)
            attributes = stack.enter_context(
                attachments._private_attributes(kernel, security, user, directory=directory)
            )
        handle = attachments._relative_open(
            _handle(parent),
            name,
            access,
            _FILE_CREATE if create else _FILE_OPEN,
            directory=directory,
            attributes=attributes,
        )
    try:
        flags = (os.O_WRONLY if write else os.O_RDONLY) | os.O_BINARY  # type: ignore[attr-defined]
        return msvcrt.open_osfhandle(handle, flags)  # type: ignore[attr-defined,no-any-return]
    except BaseException:
        kernel.CloseHandle(handle)
        raise


def _check_directory(fd: int, *, private: bool) -> None:
    """Refuse a reparse point, a non-directory, or one an untrusted account can change.

    :param fd: fd of the opened entry, with ``READ_CONTROL``.
    :param private: Also refuse any access, even read, by an untrusted account.
    :raises OSError: When the entry is refused.
    """
    kernel, security = attachments._windows()
    handle = _handle(fd)
    if not attachments._info(kernel, handle).attributes & attachments._DIRECTORY:
        raise NotADirectoryError("staging level is not a directory")
    user = attachments._current_user(kernel, security)
    attachments._validate_security(kernel, security, handle, user, cache=True, any_access=private)


def open_anchor(anchor: Path) -> int:
    """Open the anchor itself, never a link's target; ours and not writable by others."""
    try:
        fd = open_handle(anchor, FILE_TRAVERSE | FILE_READ_ATTRIBUTES | _READ_CONTROL)
    except OSError as exc:
        raise StagingRefused("unsafe_anchor") from exc
    try:
        _check_directory(fd, private=False)
    except OSError as exc:
        os.close(fd)
        raise StagingRefused("unsafe_anchor") from exc
    return fd


def open_level(parent_fd: int, name: str, *, create: bool) -> int:
    """Open (creating if asked) one private directory below *parent_fd*, never via a link."""
    try:
        if create:
            try:
                os.close(_relative_fd(parent_fd, name, _LEVEL_ACCESS, create=True, directory=True))
            except OSError as exc:
                if exc.errno not in _NAME_TAKEN:
                    raise StagingRefused("failed") from exc
        try:
            fd = _relative_fd(parent_fd, name, _LEVEL_ACCESS, create=False, directory=True)
        except OSError as exc:
            raise StagingRefused("unsafe_anchor") from exc
    except ValueError as exc:
        raise StagingRefused("failed") from exc
    try:
        _check_directory(fd, private=True)
    except OSError as exc:
        os.close(fd)
        raise StagingRefused("unsafe_anchor") from exc
    return fd


def _discard(fd: int) -> None:
    """Remove the entry *fd* holds, opened with ``DELETE``; a failed drop leaves nothing."""
    with contextlib.suppress(OSError):
        _remove_by_handle(fd)


def write(area: StagingArea, name: str, content: bytes) -> Path:
    """Write *content* as *name* in a new drop dir of *area* and return the file's path."""
    drop_id = secrets.token_hex(16)
    with upstream._descriptors() as opened:
        opened.append(open_anchor(area.anchor))
        upstream._checkpoint("anchor-opened")
        opened.append(open_level(opened[-1], STAGING_DIRNAME, create=True))
        opened.append(open_level(opened[-1], area.key, create=True))
        try:
            drop_fd = _relative_fd(
                opened[-1], drop_id, _LEVEL_ACCESS | DELETE, create=True, directory=True
            )
        except OSError as exc:
            raise StagingRefused("failed") from exc
        opened.append(drop_fd)
        upstream._checkpoint("before-create")
        try:
            file_fd = _relative_fd(
                drop_fd,
                name,
                GENERIC_WRITE | DELETE | _READ_CONTROL,
                create=True,
                directory=False,
                write=True,
            )
        except (OSError, ValueError) as exc:
            _discard(drop_fd)
            if isinstance(exc, ValueError):
                raise StagingRefused("invalid_name") from exc
            raise StagingRefused("changed" if exc.errno in _NAME_TAKEN else "failed") from exc
        try:
            view = memoryview(content)
            while view:
                view = view[os.write(file_fd, view) :]
        except OSError as exc:
            _discard(file_fd)
            os.close(file_fd)
            _discard(drop_fd)
            raise StagingRefused("failed") from exc
        os.close(file_fd)
        upstream._checkpoint("written")
        # Every level is held and holds an entry, so none was swapped: the path names the file.
        return area.anchor / STAGING_DIRNAME / area.key / drop_id / name


def _entry_names(directory: int) -> list[str]:
    """The entry names of the directory *directory* holds, read through its handle."""
    access = FILE_LIST_DIRECTORY | FILE_READ_ATTRIBUTES
    listing = open_beneath(directory, "", access, share=SHARE_ALL)
    try:
        return list_directory(listing)
    finally:
        os.close(listing)


def regular_bytes(dir_fd: int, depth: int) -> int:
    """Total size of regular files below *dir_fd*, at most *depth* levels down, never via links."""
    total = 0
    for entry in _entry_names(dir_fd):
        try:
            fd = open_beneath(dir_fd, entry, FILE_READ_ATTRIBUTES, share=SHARE_ALL)
        except OSError:
            continue
        try:
            info = os.fstat(fd)
            if is_reparse_stat(info):
                continue
            if stat.S_ISREG(info.st_mode):
                total += info.st_size
            elif stat.S_ISDIR(info.st_mode) and depth > 0:
                with contextlib.suppress(OSError):
                    total += regular_bytes(fd, depth - 1)
        finally:
            os.close(fd)
    return total


def listed_keys(data_dir: Path) -> list[str]:
    """The terminal keys that have staging below *data_dir*."""
    with upstream._descriptors() as opened:
        try:
            opened.append(open_anchor(data_dir))
            opened.append(open_level(opened[-1], STAGING_DIRNAME, create=False))
        except StagingRefused:
            return []
        return [key for key in _entry_names(opened[-1]) if upstream._valid_key(key)]


def remove_entry(parent_fd: int, name: str, depth: int) -> int:
    """Remove *name* below *parent_fd* without following links; returns entries left behind.

    A plain directory is emptied through its own handle, at most *depth* levels
    below *name*; a file, link or junction is removed as itself. An entry that
    can't be removed is left and counted; nothing raised from here carries its name.
    """
    try:
        fd = open_beneath(parent_fd, name, DELETE | FILE_READ_ATTRIBUTES)
    except FileNotFoundError:
        return 0
    except OSError:
        return 1
    left = 0
    try:
        if stat.S_ISDIR(os.fstat(fd).st_mode) and not reparse_tag(fd):
            if depth <= 0:
                return 1
            upstream._checkpoint("before-descend")
            try:
                entries = _entry_names(fd)
            except OSError:
                entries = []
                left += 1
            for entry in entries:
                left += remove_entry(fd, entry, depth - 1)
        _remove_by_handle(fd)
    except OSError:
        # Not empty because something below stayed, or not removable itself.
        left = max(left, 1)
    finally:
        os.close(fd)
    return left


def remove_area(area: StagingArea) -> None:
    """Remove everything staged for *area*'s terminal, then the staging dir if it is empty."""
    with upstream._descriptors() as opened:
        try:
            opened.append(open_anchor(area.anchor))
            staging_fd = open_level(opened[-1], STAGING_DIRNAME, create=False)
        except StagingRefused:
            return
        try:
            left = remove_entry(staging_fd, area.key, upstream._LAYOUT_DEPTH - 1)
        finally:
            os.close(staging_fd)
        # Fails, and is ignored, while another terminal still has staging here.
        with contextlib.suppress(OSError):
            fd = open_beneath(opened[-1], STAGING_DIRNAME, DELETE | FILE_READ_ATTRIBUTES)
            try:
                if stat.S_ISDIR(os.fstat(fd).st_mode) and not reparse_tag(fd):
                    _remove_by_handle(fd)
            finally:
                os.close(fd)
    if left:
        # A count only: an entry's name is a staged file's name.
        upstream.logger.warning("terminal file staging left %d entries it couldn't remove", left)


def discard(self: upstream.TerminalFileStaging, area: StagingArea, path: Path) -> None:
    """Remove one staged file's drop, as ``stage`` returned it, never following a link."""
    drop_id = path.parent.name
    in_this_terminal = path.parent.parent == area.anchor / STAGING_DIRNAME / area.key
    if not in_this_terminal or not upstream._DROP_ID.fullmatch(drop_id):
        return
    with self._lock, upstream._opened_key_dir(area) as key_fd:
        if key_fd is None:
            return
        size = 0
        with contextlib.suppress(OSError, StagingRefused):
            drop_fd = open_level(key_fd, drop_id, create=False)
            try:
                file_fd = open_beneath(drop_fd, path.name, FILE_READ_ATTRIBUTES, share=SHARE_ALL)
                try:
                    size = os.fstat(file_fd).st_size
                finally:
                    os.close(file_fd)
            finally:
                os.close(drop_fd)
        left = remove_entry(key_fd, drop_id, 1)
        if area in self._staged:
            self._staged[area] = max(0, self._staged[area] - size)
    if left:
        upstream.logger.warning("terminal file staging left %d entries it couldn't remove", left)
