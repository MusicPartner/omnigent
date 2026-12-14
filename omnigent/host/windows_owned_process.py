"""Windows ownership of the workspace runner's children: one kill-on-close job each.

The runner owns each child it starts (Git, ripgrep, the content search script)
through a POSIX process group, reads its output through the event loop and
watches its exit without reaping it. None of that worked on native Windows, so
every search and Git call failed there:

- the Proactor loop can't read the plain pipes ``subprocess.Popen`` makes, so
  each child gets overlapped output pipes instead;
- there are no process groups, so each child starts in its own Job Object and
  killing it closes the job, which ends the child and every descendant in it;
- there is no ``waitid``/``pidfd``, so the exit is watched through a process
  handle. The child's ``Popen`` holds a handle to it until the runner is done
  with it, so its process id can't be reused before then: opening it again by
  id reaches the same process.
"""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import ctypes.wintypes as wintypes
import functools
import os
import subprocess
from asyncio import windows_utils
from collections.abc import Awaitable, Callable, Sequence
from typing import IO, Any, Protocol, cast

from omnigent.inner.sandbox import ContainmentHandle
from omnigent.inner.windows_jobobject_sandbox import contain_process_tree

_SYNCHRONIZE = 0x0010_0000
_PROCESS_TERMINATE = 0x0001
_WAIT_TIMEOUT = 0x102
_ERROR_ACCESS_DENIED = 5

# The job of each started child not killed yet, by process id.
_JOBS: dict[int, ContainmentHandle] = {}


class _WinFunction(Protocol):
    restype: object
    argtypes: list[object]

    def __call__(self, *args: object) -> int:
        raise NotImplementedError


class _Kernel32(Protocol):
    OpenProcess: _WinFunction
    WaitForSingleObject: _WinFunction
    TerminateProcess: _WinFunction
    CloseHandle: _WinFunction


@functools.cache
def _kernel32() -> _Kernel32:
    kernel32 = cast(Any, ctypes).WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.TerminateProcess.restype = wintypes.BOOL
    kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    return cast(_Kernel32, kernel32)


def _open(pid: int, access: int) -> int:
    """A new handle to the child ``pid``.

    :raises ProcessLookupError: When no process has that id.
    """
    handle = _kernel32().OpenProcess(access, False, pid)
    if not handle:
        raise ProcessLookupError(cast(Any, ctypes).get_last_error(), f"No process {pid}")
    return handle


# pyrefly: ignore[missing-attribute]  # asyncio.windows_utils.Popen exists only on Windows
class OwnedPopen(windows_utils.Popen):
    """A child with output pipes the Proactor loop can read, inside its own kill-on-close job.

    Its input, when piped, stays a plain pipe: the runner writes it from a thread.

    :raises OSError: When the child can't start or can't join its job; a child
        that started is then ended and its pipes are closed before this raises.
    """

    def __init__(self, args: Sequence[str], *, stdin: int | None = None, **options: Any) -> None:
        feed: IO[bytes] | None = None
        child_end: int | None = None
        if stdin == subprocess.PIPE:
            child_end, feed_end = os.pipe()
            feed = open(feed_end, "wb", buffering=0)  # noqa: SIM115  # the runner closes it
            stdin = child_end
        try:
            super().__init__(args, stdin=stdin, **options)
        except BaseException:
            if feed is not None:
                feed.close()
            raise
        finally:
            if child_end is not None:
                os.close(child_end)
        if feed is not None:
            self.stdin = feed
        try:
            _JOBS[self.pid] = contain_process_tree(self.pid)
        except OSError:
            self._discard()
            raise

    def _discard(self) -> None:
        with contextlib.suppress(OSError):
            self.kill()
        for pipe in (self.stdin, self.stdout, self.stderr):
            if pipe is not None:
                pipe.close()
        self.wait()


async def handle_exit(pid: int, poll_seconds: float) -> None:
    """Return once ``pid`` has exited; waiting on a handle reaps nothing on Windows."""
    kernel32 = _kernel32()
    handle = _open(pid, _SYNCHRONIZE)
    try:
        while kernel32.WaitForSingleObject(handle, 0) == _WAIT_TIMEOUT:
            await asyncio.sleep(poll_seconds)
    finally:
        kernel32.CloseHandle(handle)


def kill_job(pid: int) -> None:
    """End ``pid`` and every descendant in its job; just ``pid`` once its job is gone.

    :raises PermissionError: When ``pid`` has no job left and has already exited.
    """
    job = _JOBS.pop(pid, None)
    if job is not None:
        job.close()  # kill-on-close ends every process still in the job
        return
    kernel32 = _kernel32()
    handle = _open(pid, _PROCESS_TERMINATE)
    try:
        if not kernel32.TerminateProcess(handle, 1):
            raise PermissionError(_ERROR_ACCESS_DENIED, f"Process {pid} has already exited")
    finally:
        kernel32.CloseHandle(handle)


def exit_watchers(
    watchers: list[Callable[[int], Awaitable[None]]], module: Any
) -> list[Callable[[int], Awaitable[None]]]:
    """The runner's exit watchers, with a process handle watcher added."""

    async def watch(pid: int) -> None:
        await handle_exit(pid, module._EXIT_POLL_S)

    return [*watchers, watch]


def wrap_runs_on_this_host(module: Any) -> Callable[[], bool]:
    """Git's processes are owned through jobs and process handles instead of process groups."""

    def runs_on_this_host() -> bool:
        return bool(module._EXIT_WATCHERS)

    return runs_on_this_host
