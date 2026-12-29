"""Windows CTRL_BREAK signaling for cross-platform graceful shutdown.

Windows has no SIGTERM/process-group equivalent; a child spawned with
``CREATE_NEW_PROCESS_GROUP`` instead receives ``CTRL_BREAK_EVENT``, which
Python surfaces to it as ``SIGBREAK``.
"""

from __future__ import annotations

import functools
import os
import signal
import weakref
from collections.abc import Awaitable, Callable
from contextlib import suppress
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from uvicorn import Server

# Only exists on Windows; None elsewhere so this module still imports on POSIX.
CTRL_BREAK_EVENT = getattr(signal, "CTRL_BREAK_EVENT", None)
# Only exists on Windows; None elsewhere so this module still imports on POSIX.
SIGBREAK = getattr(signal, "SIGBREAK", None)
# Process handle -> PID of children spawned with CREATE_NEW_PROCESS_GROUP.
_console_group_leaders: weakref.WeakKeyDictionary[object, int] = weakref.WeakKeyDictionary()


def remember_console_group_leader(process: object) -> None:
    """Record a child spawned with ``CREATE_NEW_PROCESS_GROUP`` as its group's leader."""
    pid = getattr(process, "pid", None)
    if isinstance(pid, int) and pid > 0:
        with suppress(TypeError):
            _console_group_leaders[process] = pid


def is_console_group_leader(process: object) -> bool:
    """Whether CTRL_BREAK to ``process.pid`` stays within that process's own group.

    Windows delivers CTRL_BREAK for a PID that leads no group to every process
    on the console, including the sender.
    """
    try:
        return _console_group_leaders.get(process) == getattr(process, "pid", None)
    except TypeError:
        return False


def record_spawned_group_leader(
    spawn: Callable[..., Awaitable[Any]], module: Any
) -> Callable[..., Awaitable[Any]]:
    """Wrap a spawn that passes ``spawn_kwargs()`` so its child accepts CTRL_BREAK."""

    @functools.wraps(spawn)
    async def spawn_and_record(*args: Any, **kwargs: Any) -> Any:
        process = await spawn(*args, **kwargs)
        if module.IS_WINDOWS:
            remember_console_group_leader(process)
        return process

    return spawn_and_record


def send_ctrl_break(pid: int) -> bool:
    """Deliver CTRL_BREAK_EVENT to ``pid``'s process group on Windows."""
    if CTRL_BREAK_EVENT is None:
        return False
    try:
        os.kill(pid, CTRL_BREAK_EVENT)
    except Exception:  # noqa: BLE001 — pid not a console process group or already gone
        return False
    return True


def install_ctrl_break_handler(server: Server) -> None:
    """Route Windows SIGBREAK (CTRL_BREAK_EVENT) to the *server*'s handler of SIGTERM.

    No-op off Windows, where ``SIGBREAK`` does not exist.
    """
    if SIGBREAK is not None:
        signal.signal(SIGBREAK, server.handle_exit)
