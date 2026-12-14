"""
Windows Job Object sandbox backend.

The Windows platform default. Unlike the Linux (``bwrap``) and macOS
(``seatbelt``) backends, which wrap the helper argv with a launcher that sets up
mount namespaces / SBPL filesystem isolation *before* exec, Windows has no
equivalent OS primitive for filesystem or network isolation. What Windows
*does* provide is the **Job Object**: a kernel container that owns a set of
processes, can enforce resource limits, and — with
``JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`` — guarantees the whole process tree is
terminated when the last handle to the job closes.

So this backend trades a different set of guarantees than its POSIX siblings:

- **Provided**: process-tree containment (the helper and every descendant are
  killed together when Omnigent closes the job handle, including on an
  unexpected Omnigent crash, since the OS closes handles of dead processes).
  No CPU or memory limits are set; only kill-on-close is. If the helper cannot
  be assigned to the job, the launch fails.
- **NOT provided**: filesystem isolation (read/write roots), network isolation,
  or syscall filtering. ``read_paths`` / ``write_paths`` / ``allow_network`` in
  the spec are therefore *advisory* here and not enforced — see the one-time
  warning emitted by :meth:`resolve`.

A Job Object cannot prepend a launcher to argv the way ``bwrap`` does — a
process is assigned to a job only after it exists. The backend therefore keeps
:meth:`wrap_launcher_argv` as the no-op default and does its work in
:meth:`post_spawn`, which the parent calls right after ``subprocess.Popen``.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
import functools
import logging
from collections.abc import Callable
from pathlib import Path
from types import TracebackType
from typing import Protocol, cast

from .datamodel import OSEnvSandboxSpec, OSEnvSpec
from .sandbox import (
    ContainmentHandle,
    SandboxBackend,
    SandboxPolicy,
    _resolve_grant_root,
    register_backend,
)

_LOGGER = logging.getLogger(__name__)

# Win32 constants (winnt.h). JobObjectExtendedLimitInformation is class 9.
_JobObjectExtendedLimitInformation = 9
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000


@functools.cache
def _warn_no_fs_isolation_once() -> None:
    """Log the Windows no-filesystem-isolation caveat once per process.

    ``functools.cache`` memoizes the (argument-free) call so operators see the
    warning a single time rather than once per spawned helper.
    """
    _LOGGER.warning(
        "windows_jobobject provides process-tree containment only; "
        "it does NOT isolate the filesystem or network. "
        "read_paths/write_paths/allow_network in os_env.sandbox are not "
        "enforced on Windows. Run on Linux/macOS for full sandboxing."
    )


class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class _IO_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_uint64),
        ("WriteOperationCount", ctypes.c_uint64),
        ("OtherOperationCount", ctypes.c_uint64),
        ("ReadTransferCount", ctypes.c_uint64),
        ("WriteTransferCount", ctypes.c_uint64),
        ("OtherTransferCount", ctypes.c_uint64),
    ]


class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
        ("IoInfo", _IO_COUNTERS),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


_PROCESS_SET_QUOTA = 0x0100
_PROCESS_TERMINATE = 0x0001


class _WinFunction(Protocol):
    restype: object
    argtypes: list[object]

    def __call__(self, *args: object) -> int | None:
        raise NotImplementedError


class _Kernel32(Protocol):
    CreateJobObjectW: _WinFunction
    SetInformationJobObject: _WinFunction
    OpenProcess: _WinFunction
    AssignProcessToJobObject: _WinFunction
    TerminateJobObject: _WinFunction
    CloseHandle: _WinFunction


class _WinLibraries(Protocol):
    kernel32: _Kernel32


def _kernel32() -> _Kernel32:
    return cast(_WinLibraries, vars(ctypes)["windll"]).kernel32


def _get_last_error() -> int:
    get_last_error = cast(Callable[[], int], vars(ctypes)["get_last_error"])
    return get_last_error()


class _JobHandle:
    """Owns a Windows Job Object handle; closing it kills the contained tree.

    Held by the parent for the helper's lifetime. Closing (explicitly or via
    ``with``) closes the kernel handle; with ``KILL_ON_JOB_CLOSE`` set, that
    terminates every still-running process in the job.
    """

    def __init__(self, handle: int) -> None:
        self._handle: int | None = handle

    def terminate(self, exit_code: int) -> None:
        """End every process in the job now, each with ``exit_code``; the handle stays open."""
        if self._handle is not None and not _kernel32().TerminateJobObject(
            wintypes.HANDLE(self._handle), exit_code
        ):
            _LOGGER.debug("windows_jobobject: TerminateJobObject failed for job handle")

    def close(self) -> None:
        if self._handle is None:
            return
        handle, self._handle = self._handle, None
        if not _kernel32().CloseHandle(wintypes.HANDLE(handle)):
            _LOGGER.debug("windows_jobobject: CloseHandle failed for job handle")

    def __enter__(self) -> _JobHandle:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()


class WindowsJobObjectSandboxBackend(SandboxBackend):
    """Process-containment backend for Windows via Job Objects.

    See the module docstring for the guarantees this does and does not provide.
    """

    type_name = "windows_jobobject"

    def launch_fingerprint(
        self,
        argv: list[str],
        policy: SandboxPolicy,
        cwd: Path,
        chdir: Path | None = None,
    ) -> object:
        """Job containment derives no launch-time masks from the filesystem."""
        del argv, policy, cwd, chdir
        return ()

    def resolve(self, spec: OSEnvSpec, cwd: Path) -> SandboxPolicy:
        """
        Build a :class:`SandboxPolicy` for the Job Object backend.

        The policy is marked ``active`` so the helper runs through the
        sandbox spawn path (private ``$TMPDIR``, ``start_in_scratch``
        support) and :meth:`post_spawn` is invoked. The read/write roots
        are carried for shape-compatibility with the POSIX backends but
        are **not enforced** — a one-time warning makes that explicit.

        :param spec: The agent's :class:`OSEnvSpec`.
        :param cwd: Effective working directory of the helper.
        :returns: A populated :class:`SandboxPolicy`.
        :raises OSError: If the host is not Windows.
        """
        if os_name() != "nt":
            raise OSError(
                "windows_jobobject sandbox is only available on Windows. "
                "Configure os_env.sandbox.type='linux_bwrap' on Linux, "
                "'darwin_seatbelt' on macOS, or 'none' to disable sandboxing."
            )

        sandbox_spec = spec.sandbox or OSEnvSandboxSpec(type=self.type_name)
        if any(grant.copy_on_write for grant in sandbox_spec.write_path_specs):
            raise ValueError("copy_on_write requires sandbox.type=linux_bwrap")
        _warn_no_fs_isolation_once()

        read_roots: list[Path] | None = None
        if sandbox_spec.read_paths is not None:
            read_roots = [_resolve_grant_root(cwd, r) for r in sandbox_spec.read_paths]
        write_roots = [
            _resolve_grant_root(cwd, grant.path) for grant in sandbox_spec.write_path_specs
        ]
        write_files = [_resolve_grant_root(cwd, f) for f in (sandbox_spec.write_files or [])]

        return SandboxPolicy(
            backend_type=self.type_name,
            active=True,
            read_roots=read_roots,
            write_roots=write_roots,
            write_files=write_files,
            # No network isolation is possible here, so report the spec's
            # request faithfully but understand it is not enforced.
            allow_network=sandbox_spec.allow_network,
            env_passthrough=(
                list(sandbox_spec.env_passthrough)
                if sandbox_spec.env_passthrough is not None
                else None
            ),
            credential_proxy=sandbox_spec.credential_proxy,
        )

    def activate(self, policy: SandboxPolicy) -> None:
        """No-op: containment is applied by :meth:`post_spawn` from the parent.

        A Job Object is assigned to a process from outside it, so there is
        nothing for the in-helper ``activate`` step to do.
        """
        del policy

    def post_spawn(self, policy: SandboxPolicy, pid: int) -> ContainmentHandle | None:
        """
        Assign the just-spawned helper ``pid`` to a kill-on-close Job Object.

        Creates an anonymous Job Object with
        ``JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE``, then assigns ``pid``. Returns a
        handle the caller holds for the helper's lifetime; closing it
        terminates the whole tree.

        Fails closed: if any Win32 call fails (for example the process is
        already in a job that forbids nesting) this raises, and the caller
        stops the helper instead of leaving it uncontained. The process exists
        before it is assigned, so a descendant it spawns in that short window
        is not covered; creating the process suspended would close the window
        but needs a spawn path of our own.

        :param policy: The resolved policy (unused: only kill-on-close is set).
        :param pid: OS process id of the just-spawned helper.
        :returns: A :class:`_JobHandle`.
        :raises OSError: If containment could not be established.
        """
        del policy
        return contain_process_tree(pid)


def contain_process_tree(pid: int) -> _JobHandle:
    """Put ``pid`` in a new kill-on-close Job Object; closing the handle kills its tree.

    Descendants ``pid`` starts after this call join the job too; one it started
    before the call is not covered.

    :raises OSError: If any Win32 call fails; no handle is left open then.
    """
    kernel32 = _kernel32()

    job = kernel32.CreateJobObjectW(None, None)
    if not job:
        raise _containment_error("CreateJobObjectW", pid)

    info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
    info.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not kernel32.SetInformationJobObject(
        wintypes.HANDLE(job),
        _JobObjectExtendedLimitInformation,
        ctypes.byref(info),
        ctypes.sizeof(info),
    ):
        error = _containment_error("SetInformationJobObject", pid)
        kernel32.CloseHandle(wintypes.HANDLE(job))
        raise error

    proc_handle = kernel32.OpenProcess(
        _PROCESS_SET_QUOTA | _PROCESS_TERMINATE, False, wintypes.DWORD(pid)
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
    return _JobHandle(job)


def _containment_error(call: str, pid: int) -> OSError:
    """Build the fail-closed error for a failed Job Object call."""
    code = _get_last_error()
    return OSError(
        code,
        f"windows_jobobject: {call} failed for pid {pid} (err={code}); "
        "refusing to run the process without Job Object containment",
    )


def os_name() -> str:
    """Indirection so tests can monkeypatch the platform check."""
    import os

    return os.name


# Configure ctypes prototypes once at import. Setting argtypes/restype keeps the
# HANDLE/DWORD widths correct on 64-bit Python (pointers must not be truncated
# to 32-bit ints).
def _configure_prototypes() -> None:
    k = _kernel32()
    k.CreateJobObjectW.restype = wintypes.HANDLE
    k.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
    k.SetInformationJobObject.restype = wintypes.BOOL
    k.SetInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.LPVOID,
        wintypes.DWORD,
    ]
    k.OpenProcess.restype = wintypes.HANDLE
    k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k.AssignProcessToJobObject.restype = wintypes.BOOL
    k.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    k.TerminateJobObject.restype = wintypes.BOOL
    k.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    k.CloseHandle.restype = wintypes.BOOL
    k.CloseHandle.argtypes = [wintypes.HANDLE]


if hasattr(ctypes, "windll"):
    _configure_prototypes()

register_backend(WindowsJobObjectSandboxBackend())
