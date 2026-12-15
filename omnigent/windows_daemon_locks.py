"""Cross-process daemon locks on Windows, where upstream's ``fcntl.flock`` is missing.

Each lock is a ``filelock`` on a sidecar ``<record>.lock`` file, so the record JSON is
never locked or rewritten. The OS drops the lock when the owning process dies.
"""

from __future__ import annotations

import contextlib
import functools
import logging
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import TYPE_CHECKING, Any

from omnigent._platform import IS_WINDOWS

if TYPE_CHECKING:
    from filelock import FileLock

_logger = logging.getLogger(__name__)
_LOCK_ATTR = "_windows_lock"


def _sidecar_path(record_path: Path) -> Path:
    """Lock file for *record_path*; a path that already ends in ``.lock`` is its own."""
    if record_path.suffix == ".lock":
        return record_path
    return record_path.with_name(record_path.name + ".lock")


def _try_lock(record_path: Path) -> FileLock | None:
    """Take the lock without waiting; ``None`` when another holder has it."""
    # Imported here so importing this module needs no site-packages (sandbox exec launcher).
    from filelock import FileLock, Timeout

    lock_path = _sidecar_path(record_path)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock = FileLock(str(lock_path), timeout=0)
    try:
        lock.acquire()
    except Timeout:
        return None
    return lock


def wrap_record_flock_is_held(original: Callable[..., Any]) -> Callable[..., Any]:
    """Probe the sidecar lock: held is ``True``, free is ``False``, unknown is ``None``."""

    @functools.wraps(original)
    def record_flock_is_held(record_path: Path) -> bool | None:
        if not IS_WINDOWS:
            return original(record_path)
        if not record_path.exists():
            return None
        try:
            lock = _try_lock(record_path)
        except OSError:
            return None
        if lock is None:
            return True
        lock.release()
        return False

    return record_flock_is_held


def wrap_try_acquire(original: Callable[..., Any]) -> Callable[..., Any]:
    """Claim the target with the sidecar lock: ``True`` taken, ``False`` owned elsewhere."""

    @functools.wraps(original)
    def try_acquire(self: Any) -> bool | None:
        if not IS_WINDOWS:
            return original(self)
        if getattr(self, _LOCK_ATTR, None) is not None:
            return True
        try:
            lock = _try_lock(self._record_path)
        except OSError:
            _logger.warning(
                "daemon lifecycle lock acquire failed for %s", self._target, exc_info=True
            )
            return None
        if lock is None:
            return False
        setattr(self, _LOCK_ATTR, lock)
        return True

    return try_acquire


def wrap_release(original: Callable[..., Any]) -> Callable[..., Any]:
    """Release the sidecar lock this process holds, leaving the record in place."""

    @functools.wraps(original)
    def release(self: Any) -> None:
        lock = getattr(self, _LOCK_ATTR, None)
        if lock is not None:
            setattr(self, _LOCK_ATTR, None)
            with contextlib.suppress(OSError):
                lock.release()
        original(self)

    return release


def wrap_maintenance_lock(original: Callable[..., Any]) -> Callable[..., Any]:
    """Give the host cleanup pass a real cross-process lock: acquired, busy or failed."""

    @contextlib.contextmanager
    def windows_maintenance_lock(path: Path) -> Iterator[str]:
        try:
            lock = _try_lock(path)
        except OSError:
            _logger.warning("host maintenance lock acquisition failed", exc_info=True)
            yield "failed"
            return
        if lock is None:
            yield "busy"
            return
        try:
            yield "acquired"
        finally:
            with contextlib.suppress(OSError):
                lock.release()

    @functools.wraps(original)
    def maintenance_lock(path: Path) -> Any:
        return windows_maintenance_lock(path) if IS_WINDOWS else original(path)

    return maintenance_lock
