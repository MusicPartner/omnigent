"""Windows ownership checks and tree shutdown for the detached local server."""

from __future__ import annotations

import contextvars
import functools
from collections.abc import Callable
from pathlib import PureWindowsPath
from typing import Any
from urllib.parse import urlsplit

import click

from omnigent import windows_utf8_mode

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
    # Covers the UTF-8 re-exec shape: python.exe -X utf8 <scripts>\omni.EXE server
    cli_arguments = windows_utf8_mode.cli_arguments(arguments) if python_executable else None
    interpreted_server = cli_arguments is not None and cli_arguments[:1] == ["server"]
    executable_server = (
        len(arguments) >= 2
        and executable in {"omni", "omni.exe", "omnigent", "omnigent.exe"}
        and arguments[1] == "server"
    )
    if not interpreted_server and not executable_server:
        module._logger.warning("Skipping unrelated local server PID %s", pid)
        return None
    return birth


_LOOPBACK_ADDRESSES = frozenset({"127.0.0.1", "::ffff:127.0.0.1"})
_ANY_ADDRESSES = frozenset({"0.0.0.0", "::"})


def _loopback_port_is_foreign(psutil: Any, port: int, host: str | None = "127.0.0.1") -> bool:
    """Whether another account, or an unreadable process, listens on *port* of loopback *host*.

    Windows lists every account's listeners with their process, but a normal account may not
    read who runs another account's process. A listener on the loopback address itself takes
    its connections before one on all addresses. A name such as localhost may also reach ::1.
    """
    listeners = [
        (connection.laddr.ip, connection.pid)
        for connection in psutil.net_connections(kind="tcp")
        if connection.status == psutil.CONN_LISTEN and connection.laddr.port == port
    ]

    def accepting(exact: frozenset[str], wildcard: frozenset[str]) -> set[int | None]:
        return {pid for ip, pid in listeners if ip in exact} or {
            pid for ip, pid in listeners if ip in wildcard
        }

    pids = accepting(_LOOPBACK_ADDRESSES, _ANY_ADDRESSES)
    if host != "127.0.0.1":
        pids |= accepting(frozenset({"::1"}), frozenset({"::"}))
    try:
        user = psutil.Process().username()
        return any(pid is None or psutil.Process(pid).username() != user for pid in pids)
    except psutil.Error:
        return True


def wrap_foreign_listener_check(
    module: Any, original: Callable[[str], bool]
) -> Callable[[str], bool]:
    """Read the listener's owner on Windows, where *original* calls every listener foreign."""

    @functools.wraps(original)
    def local_url_has_foreign_listener(server_url: str) -> bool:
        from omnigent import _platform

        if not _platform.IS_WINDOWS:
            return original(server_url)
        if module.os.environ.get(module._REUSE_OWNER_CHECK_ENV_VAR, "1").strip() == "0":
            return False
        url = urlsplit(server_url)
        return url.port is not None and _loopback_port_is_foreign(
            module.psutil, url.port, url.hostname
        )

    return local_url_has_foreign_listener


def wrap_listener_ownership(
    module: Any, original: Callable[[int, int], bool | None]
) -> Callable[[int, int], bool | None]:
    """Refuse a recorded server's port on Windows when another account listens there.

    *original* trusts every listener on Windows. That answer stays when nothing listens and
    when Windows cannot list the listeners. A listener whose process this account may not read
    counts as another account's, because another account's process looks like that. The user's
    own server can look the same when it was started as administrator; it is then not reused.
    """

    @functools.wraps(original)
    def _listener_ownership(port: int, pid: int) -> bool | None:
        from omnigent import _platform

        if not _platform.IS_WINDOWS:
            return original(port, pid)
        try:
            foreign = _loopback_port_is_foreign(module.psutil, port)
        except (module.psutil.Error, OSError):
            foreign = False
        return False if foreign else original(port, pid)

    return _listener_ownership


def wrap_terminate_pid(module: Any, original: Callable[..., None]) -> Callable[..., None]:
    """Stop a verified Windows server process tree instead of signalling the pid."""

    @functools.wraps(original)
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

    @functools.wraps(original)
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


def wrap_stop_local_server_and_daemon(
    module: Any, original: Callable[..., bool]
) -> Callable[..., bool]:
    """Report a daemon that would not stop, after the rest of the cleanup ran.

    Upstream swallows the daemon's ``ClickException`` so the server still stops. On
    Windows a surviving daemon keeps its files locked, so the error is raised once the
    server and any orphan are stopped. Elsewhere *original* runs unchanged.
    """

    @functools.wraps(original)
    def _stop_local_server_and_daemon(*args: Any, **kwargs: Any) -> bool:
        if not module.IS_WINDOWS:
            return original(*args, **kwargs)
        terminate = module._terminate_daemon
        failures: list[click.ClickException] = []

        def terminate_and_record(*terminate_args: Any, **terminate_kwargs: Any) -> Any:
            try:
                return terminate(*terminate_args, **terminate_kwargs)
            except click.ClickException as exc:
                failures.append(exc)
                raise

        # The CLI stops one server at a time, so the brief rebinding cannot race.
        module._terminate_daemon = terminate_and_record
        try:
            stopped = original(*args, **kwargs)
        finally:
            module._terminate_daemon = terminate
        if failures:
            raise failures[0]
        return stopped

    return _stop_local_server_and_daemon
