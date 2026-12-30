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


def _break_console_group(process: Any, proc_module: Any) -> bool:
    """Send CTRL_BREAK to *process*'s own console group; ``False`` when it may not get one."""
    psutil = proc_module.psutil
    pid = getattr(process, "pid", None)
    if pid is None or process.returncode is not None or pid <= 1 or pid == os.getpid():
        return False
    # Any other PID would make Windows break every process on the console.
    if not is_console_group_leader(process):
        return False
    remembered = proc_module._remember_identities(process, {})
    current = proc_module._snapshot_identities(pid)
    if remembered.get(pid) is not None and current.get(pid) != remembered[pid]:
        return False
    observed = proc_module._remember_identities(process, current)
    # Match the census identity check before signaling the console group.
    try:
        same_process = pid in observed and psutil.Process(pid).create_time() == observed[pid]
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return False
    return same_process and send_ctrl_break(pid)


def wrap_terminate_tree(original: Callable[..., None], module: Any) -> Callable[..., None]:
    """Ask a console-group leader to stop with CTRL_BREAK before its tree is terminated."""

    @functools.wraps(original)
    def terminate_tree(process: Any, *, grace: float = 0.0) -> None:
        if not module.IS_POSIX and _break_console_group(process, module):
            if not grace:
                return
            # Console children (e.g. cmd.exe running ping) may ignore CTRL_BREAK.
            with suppress(module.psutil.TimeoutExpired):
                module._wait_gone(process.pid, grace)
                return
        original(process, grace=grace)

    return terminate_tree


def install_ctrl_break_handler(server: Server) -> None:
    """Route Windows SIGBREAK (CTRL_BREAK_EVENT) to the *server*'s handler of SIGTERM.

    No-op off Windows, where ``SIGBREAK`` does not exist.
    """
    if SIGBREAK is not None:
        signal.signal(SIGBREAK, server.handle_exit)
