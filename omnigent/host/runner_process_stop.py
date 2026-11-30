"""Windows runner shutdown for :class:`omnigent.host.connect.HostProcess`.

Native Windows stops a runner by closing its whole process tree through the
shutdown endpoint, not by POSIX ``terminate``/``kill``. Kept as a decorator so
``HostProcess._stop_runner_proc`` carries a single line instead of a Windows
branch inside the POSIX body.
"""

from __future__ import annotations

import functools
import subprocess
from collections.abc import Callable
from typing import TYPE_CHECKING

from omnigent._platform import IS_WINDOWS

if TYPE_CHECKING:
    from omnigent.host.runner_zygote import ZygoteRunnerProc

    type RunnerProc = subprocess.Popen[bytes] | ZygoteRunnerProc


def stop_runner_process_tree(proc: RunnerProc) -> None:
    """Stop a runner and its descendants on native Windows. Blocking.

    :param proc: The runner process handle; must be a direct ``Popen``.
    :raises RuntimeError: If *proc* is not a direct handle or the tree did not stop.
    """
    from omnigent.inner.windows_process_shutdown import stop_processes

    if not isinstance(proc, subprocess.Popen):
        raise RuntimeError("Windows runner shutdown requires a direct process handle")
    if not stop_processes([proc]):
        raise RuntimeError(f"Runner process tree did not stop (pid={proc.pid})")


def windows_runner_stop(stop: Callable[[RunnerProc], None]) -> Callable[[RunnerProc], None]:
    """Route runner stops through the Windows process-tree shutdown on Windows.

    :param stop: The POSIX stop implementation.
    :returns: A callable that stops the process tree on Windows, else defers to *stop*.
    """

    @functools.wraps(stop)
    def _stop(proc: RunnerProc) -> None:
        if IS_WINDOWS:
            stop_runner_process_tree(proc)
            return
        stop(proc)

    return _stop
