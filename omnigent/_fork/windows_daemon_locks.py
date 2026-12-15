"""Real cross-process host daemon locks on Windows, where ``fcntl`` does not exist."""

# ruff: noqa: ARG001

from __future__ import annotations

from typing import Any

from omnigent._fork.patches import Patch, register


def _record_flock_is_held(original: Any, module: Any) -> Any:
    from omnigent import windows_daemon_locks

    return windows_daemon_locks.wrap_record_flock_is_held(original)


def _try_acquire(original: Any, module: Any) -> Any:
    from omnigent import windows_daemon_locks

    return windows_daemon_locks.wrap_try_acquire(original)


def _release(original: Any, module: Any) -> Any:
    from omnigent import windows_daemon_locks

    return windows_daemon_locks.wrap_release(original)


def _maintenance_lock(original: Any, module: Any) -> Any:
    from omnigent import windows_daemon_locks

    return windows_daemon_locks.wrap_maintenance_lock(original)


_REASON = "two hosts for one target must exclude each other; Windows has no fcntl.flock"
_FINGERPRINTS = {
    "record_flock_is_held": "a48d3b22c096ee07",
    "DaemonLifecycleLock.try_acquire": "9a6940e1c969194b",
    "DaemonLifecycleLock.release": "db3631a60739b09e",
}
for _attr, _factory in (
    ("record_flock_is_held", _record_flock_is_held),
    ("DaemonLifecycleLock.try_acquire", _try_acquire),
    ("DaemonLifecycleLock.release", _release),
):
    register(
        Patch("omnigent.host.daemon_lifecycle", _attr, _factory, _FINGERPRINTS[_attr], _REASON)
    )
register(
    Patch(
        "omnigent.host.maintenance",
        "_maintenance_lock",
        _maintenance_lock,
        "9cf99462e0be7f46",
        "the cleanup pass must run in one host at a time; Windows has no fcntl.flock",
    )
)
