"""Fail-closed kill-on-close Job Object containment for one process tree.

Used by the ``windows_jobobject`` sandbox backend and by the host's owned child
processes: a process that cannot be put in its job is refused, never run uncontained.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
import logging
from typing import Protocol, cast

from omnigent.inner import windows_jobobject_sandbox as jobs

_LOGGER = logging.getLogger(__name__)


class _TerminateKernel32(Protocol):
    TerminateJobObject: jobs._WinFunction


class KillableJobHandle(jobs._JobHandle):
    """A job handle whose processes can also be ended while it stays open."""

    def terminate(self, exit_code: int) -> None:
        """End every process in the job now, each with ``exit_code``."""
        if self._handle is None:
            return
        terminate = cast(_TerminateKernel32, jobs._kernel32()).TerminateJobObject
        terminate.restype = wintypes.BOOL
        terminate.argtypes = [wintypes.HANDLE, wintypes.UINT]
        if not terminate(wintypes.HANDLE(self._handle), exit_code):
            _LOGGER.debug("windows_jobobject: TerminateJobObject failed for job handle")


def contain_process_tree(pid: int) -> KillableJobHandle:
    """Put ``pid`` in a new kill-on-close Job Object; closing the handle kills its tree.

    Descendants ``pid`` starts after this call join the job too. One it started
    before the call is not covered: creating the process suspended closes that
    window, and needs a spawn path of the caller's own.

    :raises OSError: If any Win32 call fails; no handle is left open then.
    """
    kernel32 = jobs._kernel32()

    job = kernel32.CreateJobObjectW(None, None)
    if not job:
        raise _containment_error("CreateJobObjectW", pid)

    info = jobs._JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
    info.BasicLimitInformation.LimitFlags = jobs._JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not kernel32.SetInformationJobObject(
        wintypes.HANDLE(job),
        jobs._JobObjectExtendedLimitInformation,
        ctypes.byref(info),
        ctypes.sizeof(info),
    ):
        error = _containment_error("SetInformationJobObject", pid)
        kernel32.CloseHandle(wintypes.HANDLE(job))
        raise error

    proc_handle = kernel32.OpenProcess(
        jobs._PROCESS_SET_QUOTA | jobs._PROCESS_TERMINATE, False, wintypes.DWORD(pid)
    )
    if not proc_handle:
        error = _containment_error("OpenProcess", pid)
        kernel32.CloseHandle(wintypes.HANDLE(job))
        raise error

    try:
        if not kernel32.AssignProcessToJobObject(
            wintypes.HANDLE(job), wintypes.HANDLE(proc_handle)
        ):
            error = _containment_error("AssignProcessToJobObject", pid)
            kernel32.CloseHandle(wintypes.HANDLE(job))
            raise error
    finally:
        kernel32.CloseHandle(wintypes.HANDLE(proc_handle))

    _LOGGER.debug("windows_jobobject: assigned pid %d to job", pid)
    return KillableJobHandle(job)


def _containment_error(call: str, pid: int) -> OSError:
    """Build the fail-closed error for a failed Job Object call."""
    code = jobs._get_last_error()
    return OSError(
        code,
        f"windows_jobobject: {call} failed for pid {pid} (err={code}); "
        "refusing to run the process without Job Object containment",
    )
