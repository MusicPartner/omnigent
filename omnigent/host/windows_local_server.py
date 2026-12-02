"""Windows ownership checks and tree shutdown for the detached local server."""

from __future__ import annotations

import contextvars
from collections.abc import Callable
from pathlib import PureWindowsPath
from typing import Any

import click

_PIDFILE_TRACKED: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "local_server_pidfile_tracked", default=False
)


def server_birth(module: Any, pid: int, *, created_before: float | None = None) -> float | None:
    """Verify a Windows server command before granting ownership of its tree."""
    psutil = module.psutil
    try:
        process = psutil.Process(pid)
        birth = process.create_time()
        arguments = process.cmdline()
    except psutil.NoSuchProcess:
        return None
    except psutil.Error as exc:
        raise click.ClickException(f"Cannot verify local server process {pid} ownership.") from exc
    if created_before is not None and birth > created_before + 0.001:
        module._logger.warning("Skipping recycled local server PID %s", pid)
        return None
    executable = PureWindowsPath(arguments[0]).name.casefold() if arguments else ""
    python_executable = executable.startswith(("python", "pypy")) or executable in {"py", "py.exe"}
    module_server = python_executable and any(
        all(argument.startswith("-") for argument in arguments[1:index])
        and arguments[index : index + 3]
        in (["-m", "omnigent.cli", "server"], ["-m", "omnigent", "server"])
        for index in range(1, len(arguments) - 2)
    )
    executable_server = (
        len(arguments) >= 2
        and PureWindowsPath(arguments[0]).name.casefold()
        in {"omni", "omni.exe", "omnigent", "omnigent.exe"}
        and arguments[1] == "server"
    )
    if not module_server and not executable_server:
        module._logger.warning("Skipping unrelated local server PID %s", pid)
        return None
    return birth


def wrap_terminate_pid(module: Any, original: Callable[..., None]) -> Callable[..., None]:
    """Stop a verified Windows server process tree instead of signalling the pid."""

    def _terminate_pid(pid: int, *, created_before: float | None = None) -> None:
        from omnigent import _platform

        if not _platform.IS_WINDOWS:
            original(pid)
            return
        if created_before is None and _PIDFILE_TRACKED.get():
            try:
                created_before = module._LOCAL_SERVER_PID_PATH.stat().st_mtime
            except FileNotFoundError:
                return
            except OSError as exc:
                raise click.ClickException(
                    "Cannot verify local server pidfile ownership."
                ) from exc
        if not module._pid_alive(pid):
            return
        from omnigent.inner import windows_process_shutdown

        birth = server_birth(module, pid, created_before=created_before)
        if birth is None:
            return
        if not windows_process_shutdown.stop_process(
            pid, grace_seconds=30.0, expected_create_time=birth
        ):
            raise click.ClickException(f"Local server process tree for {pid} did not stop.")

    return _terminate_pid


def wrap_stop_local_server(original: Callable[..., None]) -> Callable[..., None]:
    """Mark the pidfile-tracked stop so its pid is pinned to the pidfile's age."""

    def stop_local_omnigent_server(*args: Any, **kwargs: Any) -> None:
        from omnigent import _platform

        if not _platform.IS_WINDOWS:
            return original(*args, **kwargs)
        token = _PIDFILE_TRACKED.set(True)
        try:
            return original(*args, **kwargs)
        finally:
            _PIDFILE_TRACKED.reset(token)

    return stop_local_omnigent_server
