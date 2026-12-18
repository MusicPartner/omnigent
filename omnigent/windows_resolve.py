"""``Path.resolve`` without the ``\\\\?\\`` prefix Windows' realpath can leave on a racing path.

Non-strict ``ntpath.realpath`` strips the extended-length prefix only when the stripped path
still resolves the same; a directory created or renamed by another thread in between leaves
it on (``\\\\?\\C:\\cache\\agent``). Comparing that to the plain path then reads as a link
redirect. Only the prefix goes: any real redirect still yields a different path.
"""

from __future__ import annotations

import functools
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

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
