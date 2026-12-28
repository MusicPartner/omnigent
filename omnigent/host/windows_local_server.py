"""Windows ownership checks and tree shutdown for the detached local server."""

from __future__ import annotations

import contextlib
import contextvars
import functools
from collections.abc import Callable
from pathlib import PureWindowsPath
from typing import Any
from urllib.parse import urlsplit

from omnigent import windows_utf8_mode

_PIDFILE_TRACKED: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "local_server_pidfile_tracked", default=False
)


def server_birth(module: Any, pid: int, *, created_before: float | None = None) -> float | None:
    """Verify a Windows server command before granting ownership of its tree."""
    import click  # not at the top: the hooks import this module for each tool call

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


def _loopback_listeners(psutil: Any, port: int, host: str | None = "127.0.0.1") -> set[int | None]:
    """The processes, of any account, that can accept a connection to *port* of loopback *host*.

    A listener on the loopback address itself takes its connections before one on all
    addresses. A name such as localhost may also reach ::1.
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
    return pids


def _run_by_this_account(psutil: Any, pids: set[int | None]) -> bool | None:
    """``False`` when another account runs one of *pids*, ``None`` when an owner is unreadable.

    A normal account may not read who runs another account's process, nor always who runs its
    own process that was started as administrator. Without its domain, a domain account may
    not even read its own name.
    """
    try:
        user = psutil.Process().username()
    except (psutil.Error, OSError):
        return None
    answer: bool | None = True
    for pid in pids:
        try:
            if pid is None:
                answer = None
            elif psutil.Process(pid).username() != user:
                return False
        except (psutil.Error, OSError):
            answer = None
    return answer


def _took_over_the_pid(module: Any, pid: int) -> bool:
    """Whether *pid* is now another process than the server: one younger than the pidfile."""
    born = module.psutil.Process(pid).create_time()
    return born > module._LOCAL_SERVER_PID_PATH.stat().st_mtime


def _in_process_tree(module: Any, pid: int, listeners: set[int | None]) -> bool:
    """Whether *pid* or its children are all of *listeners*.

    The listener can be a child: the python.exe of a virtual environment starts the real
    interpreter.
    """
    children = module.psutil.Process(pid).children(recursive=True)
    return listeners <= {pid, *(child.pid for child in children)}


def _is_recorded_server(module: Any, pid: int, listeners: set[int | None]) -> bool:
    """Whether *listeners* all belong to the process tree that the pidfile was written for."""
    try:
        return not _took_over_the_pid(module, pid) and _in_process_tree(module, pid, listeners)
    except (module.psutil.Error, OSError):
        return False


def _listeners_are_ours(module: Any, pid: int | None, listeners: set[int | None]) -> bool | None:
    """Whether this account runs *listeners*; ``None`` when that cannot be verified.

    A listener whose owner cannot be read is another account's or the user's own server
    started as administrator, so only the server recorded as *pid* is accepted then.
    """
    ours = _run_by_this_account(module.psutil, listeners)
    if ours is None and pid is not None and _is_recorded_server(module, pid, listeners):
        return True
    return ours


def wrap_foreign_listener_check(
    module: Any, original: Callable[[str], bool]
) -> Callable[[str], bool]:
    """Read the listener's owner on Windows, where *original* calls every listener foreign.

    No listener counts as foreign too. Windows tries a closed loopback port for two seconds,
    and whoever takes the port in that time would get the request with its login. When Windows
    does not list the listeners, nobody knows who would get it.
    """

    @functools.wraps(original)
    def local_url_has_foreign_listener(server_url: str) -> bool:
        from omnigent import _platform

        if not _platform.IS_WINDOWS:
            return original(server_url)
        if module.os.environ.get(module._REUSE_OWNER_CHECK_ENV_VAR, "1").strip() == "0":
            return False
        url = urlsplit(server_url)
        if url.port is None:
            return False
        try:
            listeners = _loopback_listeners(module.psutil, url.port, url.hostname)
        except (module.psutil.Error, OSError):
            return True
        if not listeners:
            return True
        recorded = module._read_local_server_pid_file()
        pid = recorded[0] if recorded is not None and recorded[1] == url.port else None
        return _listeners_are_ours(module, pid, listeners) is not True

    return local_url_has_foreign_listener


def nothing_listens(module: Any, server_url: str) -> bool:
    """Whether *server_url*'s port is free, to say why a connection was refused."""
    url = urlsplit(server_url)
    try:
        return url.port is not None and not _loopback_listeners(
            module.psutil, url.port, url.hostname
        )
    except (module.psutil.Error, OSError):
        return False


def forget_dead_server(module: Any, server_url: str) -> None:
    """Drop the record of a dead local server when the user names *server_url* for a host.

    Another server then has that port, such as IIS or a port proxy under a service account.
    With the record left, for example by a restart of the PC, every runner would refuse it.
    """
    if not module.local_url_is_recorded_server(server_url):
        return
    pid, port = module._read_local_server_pid_file()
    with contextlib.suppress(module.psutil.Error, OSError):
        if module._pid_alive(pid) and (
            not _took_over_the_pid(module, pid)
            # After a clock change the server itself can look younger than its pidfile.
            or _in_process_tree(module, pid, _loopback_listeners(module.psutil, port))
        ):
            return
        module._LOCAL_SERVER_PID_PATH.unlink()
        module._logger.info("Dropped the record of a local server that no longer runs")


def wrap_listener_ownership(
    module: Any, original: Callable[[int, int], bool | None]
) -> Callable[[int, int], bool | None]:
    """Refuse a recorded server's port on Windows when another account listens there.

    *original* trusts every listener on Windows. A list that Windows does not give verifies
    nothing. A port where nothing listens is not the server's, as on Linux.
    """

    @functools.wraps(original)
    def _listener_ownership(port: int, pid: int) -> bool | None:
        from omnigent import _platform

        if not _platform.IS_WINDOWS:
            return original(port, pid)
        try:
            listeners = _loopback_listeners(module.psutil, port)
        except (module.psutil.Error, OSError):
            return None
        ours = bool(listeners) and _listeners_are_ours(module, pid, listeners)
        return original(port, pid) if ours else ours

    return _listener_ownership


def wrap_unverifiable_server_refusal(
    module: Any, original: Callable[[], None]
) -> Callable[[], None]:
    """Start a new server when an own program has the pid of a dead one.

    *original* takes that program for the server while another account has the port, and
    suggests to switch the owner check off.
    """

    @functools.wraps(original)
    def _raise_if_recorded_server_unverifiable() -> None:
        from omnigent import _platform

        recorded = module._read_local_server_pid_file() if _platform.IS_WINDOWS else None
        if recorded is not None:
            pid, port = recorded
            with contextlib.suppress(module.psutil.Error, OSError):
                # After a clock change the server itself can look younger than its pidfile.
                if _took_over_the_pid(module, pid) and not _in_process_tree(
                    module, pid, _loopback_listeners(module.psutil, port)
                ):
                    return
        original()

    return _raise_if_recorded_server_unverifiable


def wrap_terminate_pid(module: Any, original: Callable[..., None]) -> Callable[..., None]:
    """Stop a verified Windows server process tree instead of signalling the pid."""

    @functools.wraps(original)
    def _terminate_pid(pid: int, *, created_before: float | None = None) -> None:
        from omnigent import _platform

        if not _platform.IS_WINDOWS:
            original(pid)
            return
        import click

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
        import click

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
