"""Windows ownership of the workspace runner's children: one kill-on-close job each.

The runner owns each child it starts (Git, ripgrep, the content search script)
through a POSIX process group, reads its output through the event loop and
watches its exit without reaping it. None of that worked on native Windows, so
every search and Git call failed there:

- the Proactor loop can't read the plain pipes ``subprocess.Popen`` makes, so
  each child gets overlapped output pipes instead;
- there are no process groups, so each child is created suspended, put in its
  own Job Object and only then resumed, so it and every descendant it starts
  are in the job from their first instruction. Killing it ends the job;
- there is no ``waitid``/``pidfd``, so the exit is watched through a process
  handle. The child's ``Popen`` holds a handle to it until the runner is done
  with it, so its process id can't be reused before then: opening it again by
  id reaches the same process.

A child the runner kills while it runs reports ``-9``, as a POSIX child killed
by ``SIGKILL`` does, so a killed Git never reads as a success.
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

import psutil

from omnigent.inner.windows_jobobject_sandbox import contain_process_tree

_SYNCHRONIZE = 0x0010_0000
_WAIT_TIMEOUT = 0x102
# Suspended until it is in its job; its own process group, so the host's Ctrl+C
# doesn't reach it; and a hidden console instead of a new window.
_CREATION_FLAGS = (
    getattr(subprocess, "CREATE_SUSPENDED", 0x4)
    | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200)
    | getattr(subprocess, "CREATE_NO_WINDOW", 0x0800_0000)
)
# The status Windows gives the processes a kill ends; never read as the child's own.
_KILL_EXIT_CODE = 1
# What a child killed while it ran reports: POSIX's -SIGKILL.
KILLED_RETURNCODE = -9

# Each started child the runner hasn't killed yet, by process id.
_OWNED: dict[int, OwnedPopen] = {}


class _WinFunction(Protocol):
    restype: object
    argtypes: list[object]

    def __call__(self, *args: object) -> int:
        raise NotImplementedError


class _Kernel32(Protocol):
    OpenProcess: _WinFunction
    WaitForSingleObject: _WinFunction
    CloseHandle: _WinFunction


@functools.cache
def _kernel32() -> _Kernel32:
    kernel32 = cast(Any, ctypes).WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    return cast(_Kernel32, kernel32)


def _resume(pid: int) -> None:
    """Let the suspended child ``pid`` run.

    :raises OSError: When it can't be resumed.
    """
    try:
        psutil.Process(pid).resume()
    except psutil.Error as error:
        raise OSError(f"Couldn't resume process {pid}: {error}") from error


# pyrefly: ignore[missing-attribute]  # asyncio.windows_utils.Popen exists only on Windows
class OwnedPopen(windows_utils.Popen):
    """A child with output pipes the Proactor loop can read, inside its own kill-on-close job.

    Its input, when piped, stays a plain pipe: the runner writes it from a thread.

    :raises OSError: When the child can't start or can't join its job; a child
        that was created is then ended before it ran, and its pipes are closed.
    """

    def __init__(self, args: Sequence[str], *, stdin: int | None = None, **options: Any) -> None:
        feed: IO[bytes] | None = None
        child_end: int | None = None
        if stdin == subprocess.PIPE:
            child_end, feed_end = os.pipe()
            feed = open(feed_end, "wb", buffering=0)  # noqa: SIM115  # the runner closes it
            stdin = child_end
        options["creationflags"] = options.get("creationflags", 0) | _CREATION_FLAGS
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
        self._killed = False
        try:
            self._job = contain_process_tree(self.pid)
        except OSError:
            self._discard()  # still suspended: it never ran, so nothing else started
            raise
        try:
            _resume(self.pid)
        except OSError:
            self._job.terminate(_KILL_EXIT_CODE)
            self._job.close()
            self._discard()
            raise
        _OWNED[self.pid] = self

    def _discard(self) -> None:
        with contextlib.suppress(OSError):
            self.kill()
        for pipe in (self.stdin, self.stdout, self.stderr):
            if pipe is not None:
                pipe.close()
        self.wait()

    def kill_tree(self) -> None:
        """End the child, if it still runs, and every descendant in its job."""
        running = super().poll() is None
        self._job.terminate(_KILL_EXIT_CODE)
        self._job.close()
        self._killed = running

    def poll(self) -> int | None:
        code = super().poll()
        return self._reported(code)

    def wait(self, timeout: float | None = None) -> int:
        code = super().wait(timeout)
        reported = self._reported(code)
        assert reported is not None
        return reported

    def _reported(self, code: int | None) -> int | None:
        if code is not None and self._killed:
            self.returncode = KILLED_RETURNCODE
            return KILLED_RETURNCODE
        return code


async def handle_exit(pid: int, poll_seconds: float) -> None:
    """Return once ``pid`` has exited; waiting on a handle reaps nothing on Windows.

    :raises ProcessLookupError: When no process has that id.
    """
    kernel32 = _kernel32()
    handle = kernel32.OpenProcess(_SYNCHRONIZE, False, pid)
    if not handle:
        raise ProcessLookupError(cast(Any, ctypes).get_last_error(), f"No process {pid}")
    try:
        while kernel32.WaitForSingleObject(handle, 0) == _WAIT_TIMEOUT:
            await asyncio.sleep(poll_seconds)
    finally:
        kernel32.CloseHandle(handle)


def kill_job(pid: int) -> None:
    """End the child ``pid`` and every descendant in its job.

    :raises ProcessLookupError: When the runner owns no such child, or it was killed already.
    """
    owned = _OWNED.pop(pid, None)
    if owned is None:
        raise ProcessLookupError(f"No owned process {pid}")
    owned.kill_tree()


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
