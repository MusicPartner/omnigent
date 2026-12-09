"""Let exiting runners leave a worktree before Windows removes it.

A process's working directory cannot be deleted on Windows. The server removes a worktree
right after stopping or deleting its session, while that session's runner may still be
running; ``git worktree remove`` would then fail or remove the folder only in part. The
server removes a worktree only when no live session uses it, so a runner still working
there after a short wait belongs to the removed session and is stopped.
"""

from __future__ import annotations

import contextlib
import contextvars
import functools
import ntpath
import time
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

import psutil

from omnigent._platform import IS_WINDOWS

if TYPE_CHECKING:
    from omnigent.host.connect import HostProcess

# Pooled runners keep the pool worker's command line after the handoff.
_RUNNER_MODULES = frozenset({"omnigent.runner._entry", "omnigent.runner.windows_pool_worker"})
RELEASE_WAIT_SECONDS = 5.0
STOP_WAIT_SECONDS = 5.0
_POLL_SECONDS = 0.5

# The host handling a remove request; worker threads inherit it through ``to_thread``.
_removing_host: contextvars.ContextVar[HostProcess | None] = contextvars.ContextVar(
    "removing_host", default=None
)


def _claim_as_stopping(host: HostProcess, pids: set[int]) -> None:
    """Untrack the host's runners among ``pids`` so their watcher reads the exit as a stop."""
    for runner_id, handle in list(host._runners.items()):
        if handle.proc.pid in pids and host._runners.pop(runner_id, None) is handle:
            handle.stop_requested = True


def _inside(path: str, folder: str) -> bool:
    path, folder = (ntpath.normcase(ntpath.normpath(value)) for value in (path, folder))
    return path == folder or path.startswith(folder.rstrip("\\") + "\\")


def runners_in(folder: str) -> list[int]:
    """Return the ids of omnigent runner processes whose working directory is in ``folder``."""
    pids = []
    for process in psutil.process_iter(["cmdline"]):
        try:
            if _RUNNER_MODULES.intersection(process.info["cmdline"] or []) and _inside(
                process.cwd(), folder
            ):
                pids.append(process.pid)
        except (psutil.Error, OSError):
            continue
    return pids


def wait_for_runners_to_leave(folder: str, timeout: float = RELEASE_WAIT_SECONDS) -> list[int]:
    """Wait until no runner works in ``folder``; return the ids still there at the timeout."""
    deadline = time.monotonic() + timeout
    while (remaining := runners_in(folder)) and time.monotonic() < deadline:
        time.sleep(_POLL_SECONDS)
    return remaining


def stop_runners_in(folder: str) -> list[int]:
    """Stop the runner process trees still working in ``folder``; return the ids that remain."""
    processes: list[psutil.Process] = []
    for pid in runners_in(folder):
        try:
            runner = psutil.Process(pid)
            processes += [runner, *runner.children(recursive=True)]
        except psutil.Error:
            continue
    if (host := _removing_host.get()) is not None:
        _claim_as_stopping(host, {process.pid for process in processes})
    for process in processes:
        with contextlib.suppress(psutil.Error):
            process.terminate()
    _gone, alive = psutil.wait_procs(processes, timeout=STOP_WAIT_SECONDS)
    for process in alive:
        with contextlib.suppress(psutil.Error):
            process.kill()
    return wait_for_runners_to_leave(folder, timeout=STOP_WAIT_SECONDS)


def wrap_remove_worktree(original: Callable[..., None]) -> Callable[..., None]:
    """Return ``remove_worktree`` that first lets exiting runners leave the folder on Windows."""

    @functools.wraps(original)
    def remove_worktree(*, worktree_path: str, **kwargs: Any) -> None:
        if IS_WINDOWS and wait_for_runners_to_leave(worktree_path):
            stop_runners_in(worktree_path)
        original(worktree_path=worktree_path, **kwargs)

    return remove_worktree


def wrap_handle_remove_worktree(
    original: Callable[..., Awaitable[Any]],
) -> Callable[..., Awaitable[Any]]:
    """Return ``HostProcess._handle_remove_worktree`` that lets the cleanup mark runner stops."""

    @functools.wraps(original)
    async def handle_remove_worktree(self: HostProcess, *args: Any, **kwargs: Any) -> Any:
        token = _removing_host.set(self)
        try:
            return await original(self, *args, **kwargs)
        finally:
            _removing_host.reset(token)

    return handle_remove_worktree
