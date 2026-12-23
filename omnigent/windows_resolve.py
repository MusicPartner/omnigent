"""``Path.resolve`` without the ``\\\\?\\`` prefix Windows' realpath can leave on a racing path.

Non-strict ``ntpath.realpath`` strips the extended-length prefix only when the stripped path
still resolves the same; a directory created or renamed by another thread in between leaves
it on (``\\\\?\\C:\\cache\\agent``). Comparing that to the plain path then reads as a link
redirect. Only the prefix goes: any real redirect still yields a different path.
"""

from __future__ import annotations

import contextlib
import copy
import functools
import ntpath
import os
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, Self

from omnigent._platform import IS_WINDOWS


def _plain(resolved: Path) -> Path:
    if not IS_WINDOWS:
        return resolved
    from omnigent import windows_paths

    return Path(windows_paths.without_verbatim_prefix(str(resolved)))


def resolve_plain(path: Path) -> Path:
    """Resolve *path* non-strictly; on Windows, drop an extended-length prefix.

    :param path: The path to resolve, e.g. ``Path("C:/cache/agent")``.
    :returns: The resolved path, e.g. ``Path("C:/cache/agent")``, never ``\\\\?\\C:\\...``.
    """
    return _plain(path.resolve(strict=False))


def wrap_resolve_cache_root(original: Callable[[Any], Path]) -> Callable[[Any], Path]:
    """Return (and memoize) ``AgentCache``'s resolved cache root without the prefix."""

    @functools.wraps(original)
    def _resolve_cache_root(self: Any) -> Path:
        root = _plain(original(self))
        if self._resolved_cache_root is not None:
            self._resolved_cache_root = root
        return root

    return _resolve_cache_root


def wrap_published_location(original: Any, module: Any) -> Any:
    from omnigent.windows_reparse import GENERIC_READ, open_resolved

    @functools.wraps(original)
    def published_location(workdir: Path) -> str | None:
        try:
            fd = open_resolved(workdir / module._LOCATION_MARKER, GENERIC_READ)
            with os.fdopen(fd, encoding="utf-8") as marker:
                return marker.read()
        except OSError:
            return None

    return published_location


# What Windows answers to renaming a folder while a file in it is open.
_ERROR_ACCESS_DENIED = 5
# About 1.6 s in all: some callers load an agent on the server's event loop.
PUBLISH_ATTEMPTS = 9


class _StagedFolder(Path):
    """A folder whose rename waits until nothing has a file in it open."""

    def rename(self, target: str | os.PathLike[str]) -> Self:
        from omnigent.windows_file_locks import wrap_retry_on_sharing_violation

        try:
            return super().rename(target)
        except PermissionError as exc:
            if getattr(exc, "winerror", None) != _ERROR_ACCESS_DENIED:
                raise
        retry = wrap_retry_on_sharing_violation(super().rename, attempts=PUBLISH_ATTEMPTS)
        return retry(target)


def wrap_extract_and_cache(original: Any) -> Any:
    """Let a cold load publish its staging folder once a scanner has read the new files.

    ``AgentCache.replace`` stages the same way but has moved the old folder away by then,
    so it must not wait. The load therefore runs on a copy of the cache, which shares its
    specs, with a staging folder of its own; the spec is read from the plain path.
    """

    @functools.wraps(original)
    def _extract_and_cache(self: Any, *args: Any, **kwargs: Any) -> Any:
        @contextlib.contextmanager
        def staging_dir() -> Iterator[Path]:
            with self._staging_dir() as folder:
                yield _StagedFolder(folder)

        def load_spec(source: Any, *, dest: Path | None = None, **options: Any) -> Any:
            return self._load_spec(source, dest=dest and Path(dest), **options)

        loader = copy.copy(self)
        loader._staging_dir = staging_dir
        loader._load_spec = load_spec
        return original(loader, *args, **kwargs)

    return _extract_and_cache


def wrap_cache_path(original: Callable[[Any, str], Path]) -> Callable[[Any, str], Path]:
    """On Windows, run ``AgentCache._cache_path``'s checks with :func:`resolve_plain`.

    Upstream compares ``path.resolve(strict=False)`` with the path, so a racing
    prefix on the agent directory reads as a link redirect. Paths resolving
    outside the cache root at check time are refused, but a concurrent junction
    swap can still redirect a later access.
    """
    if not IS_WINDOWS:
        return original

    @functools.wraps(original)
    def _cache_path(self: Any, agent_id: str) -> Path:
        component = os.path.basename(agent_id)
        if (
            not component
            or component in {".", ".."}
            or component.casefold() == ".staging"
            or component != agent_id
            or "\\" in component
            or "\x00" in component
        ):
            raise ValueError(f"unsafe agent id for cache path: {agent_id!r}")
        cache_root = self._resolve_cache_root()
        normalized_path = os.path.normpath(cache_root / component)
        if not normalized_path.startswith(os.path.join(cache_root, "")):
            raise ValueError(f"unsafe agent id for cache path: {agent_id!r}")
        path = Path(normalized_path)
        if path.parent != cache_root or resolve_plain(path) != path:
            raise ValueError(f"unsafe agent id for cache path: {agent_id!r}")
        return path

    return _cache_path


def _is_plain_name(part: str) -> bool:
    """Whether *part* names an entry of its own in the folder it is joined onto.

    Windows is asked: which names are devices depends on its version (``con`` is an ordinary
    file name on Windows 11), and it drops trailing dots and spaces, so ``...`` names the
    folder itself. A colon starts a drive or a stream. A name holds at most 255 UTF-16 units.
    """
    path = "C:\\scope\\" + part
    fits = len(part.encode("utf-16-le")) <= 2 * 255
    return fits and ":" not in part and ntpath.abspath(path) == path


def wrap_space_resolve(original: Callable[[Any, str], Path], module: Any) -> Any:
    """Run ``LocalSpaceFiles._resolve``'s check with :func:`resolve_plain`, for plain names only.

    A racing prefix made a path inside the scope look like an escape. The answer is the path
    without links below the store's own folder, so the calls that follow can refuse any link.
    """

    @functools.wraps(original)
    def _resolve(self: Any, path: str) -> Path:
        parts = module.validate_relative_path(path)
        if not all(map(_is_plain_name, parts)):
            raise module.InvalidInput("Invalid space file path")
        store = self._tmp_dir.parent
        scope = _plain(store.resolve() / self._root.relative_to(store))
        try:
            return self._root / resolve_plain(self._root.joinpath(*parts)).relative_to(scope)
        except ValueError:
            raise module.InvalidInput("Space file path escapes its scope") from None

    return _resolve


def wrap_space_delete_tree(
    original: Callable[[Any, str], None], module: Any
) -> Callable[[Any, str], None]:
    """Delete a link in the scope itself, as elsewhere, and not the folder it leads to."""

    @functools.wraps(original)
    def delete_tree(self: Any, path: str) -> None:
        def _resolve(path: str) -> Path:
            *parents, name = module.validate_relative_path(path)
            if not _is_plain_name(name):
                raise module.InvalidInput("Invalid space file path")
            return (self._resolve("/".join(parents)) if parents else self._root) / name

        files = copy.copy(self)
        files._resolve = _resolve
        original(files, path)

    return delete_tree


def wrap_list_owned_page(original: Callable[..., Any], module: Any) -> Callable[..., Any]:
    """Leave a space whose folder leads out of the store off its owner's page.

    Its index entry stays, so the space is back once its folder is.
    """

    @functools.wraps(original)
    def list_owned_page(
        self: Any, owner_id: str, *, owner_registration: str | None = None, **page: Any
    ) -> Any:
        refused: set[str] = set()

        def _read_metadata(space_id: str) -> Any:
            try:
                return self._read_metadata(space_id)
            except module.InvalidInput:
                refused.add(space_id)
                # Read as this owner's: upstream drops the index entry of any other.
                return module.Space(space_id, owner_id, "", 0.0, owner_registration)

        store = copy.copy(self)
        store._read_metadata = _read_metadata
        # The index is still kept up by the store itself.
        store._drop_empty_segment = self._drop_empty_segment
        owned, cursor = original(store, owner_id, owner_registration=owner_registration, **page)
        return [space for space in owned if space.id not in refused], cursor

    return list_owned_page


# How long one call empties the trash: whoever holds an oplock on a file can keep its removal
# waiting, and Windows has no flag against that.
_TRASH_SECONDS = 2.0


def wrap_drain_trash(original: Callable[..., int], module: Any) -> Callable[..., int]:
    """Empty the trash through handles, with upstream's bound on the entries looked at.

    What is still there after :data:`_TRASH_SECONDS` stays for a later call.

    Whoever held a deleted folder open can swap a folder in the trash while it is walked; a
    link goes as the link, and a trash folder that is itself one is left alone.
    """
    from omnigent.windows_reparse import (
        FILE_LIST_DIRECTORY,
        SHARE_ALL,
        LinkComponentError,
        cancelled_after,
        delete_entry,
        hold_beneath,
        iter_directory,
        open_beneath,
    )

    @functools.wraps(original)
    def _drain_trash(trash: Path, budget: int | None = None) -> int:
        left = module._TRASH_ENTRIES_PER_CALL if budget is None else budget
        removed = 0
        deadline = time.perf_counter() + _TRASH_SECONDS

        def empty(directory: int) -> None:
            nonlocal left, removed
            listing = open_beneath(directory, "", FILE_LIST_DIRECTORY, share=SHARE_ALL)
            try:
                for name in iter_directory(listing):
                    if left <= 0 or time.perf_counter() >= deadline:
                        return
                    left -= 1
                    # What is in use, or nested too deep to enter, stays for a later call.
                    with contextlib.suppress(OSError, RecursionError):
                        delete_entry(directory, name, contents=empty, wait_for_oplock=False)
                        removed += 1
            finally:
                os.close(listing)

        try:
            with (
                contextlib.suppress(FileNotFoundError, NotADirectoryError, LinkComponentError),
                hold_beneath(trash.parent, (trash.name,)) as held,
                cancelled_after(_TRASH_SECONDS),
            ):
                empty(held)
        except OSError:
            # Any call that is under way at the deadline is cancelled, also a listing.
            if time.perf_counter() < deadline:
                raise
        return removed

    return _drain_trash
