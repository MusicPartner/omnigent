"""Windows host-process, runner and daemon shutdown mechanics.

Native Windows stops processes by closing their whole tree through the shutdown
endpoint rather than POSIX signals. :mod:`omnigent.host.connect` and
:mod:`omnigent.cli` rebind their POSIX entry points to the wrappers below at
module end, so the upstream function bodies stay untouched.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import subprocess
from collections.abc import Callable
from typing import Any

import click
import psutil

from omnigent._platform import IS_WINDOWS

_logger = logging.getLogger(__name__)


def cleanup_runners(upstream: Callable[[Any], None]) -> Callable[[Any], None]:
    """Wrap ``HostProcess._cleanup_runners`` to stop runner trees on Windows.

    :param upstream: The POSIX implementation.
    :returns: A method that closes every runner process tree on Windows.
    """

    @functools.wraps(upstream)
    def _cleanup_runners(self: Any) -> None:
        if not IS_WINDOWS:
            upstream(self)
            return
        from omnigent.inner.windows_process_shutdown import stop_processes

        processes: list[subprocess.Popen[bytes]] = []
        for runner_id, handle in self._runners.items():
            if not isinstance(handle.proc, subprocess.Popen):
                raise RuntimeError("Windows runner shutdown requires direct process handles")
            if handle.proc.poll() is None:
                _logger.info("Terminating runner %s on shutdown", runner_id)
            processes.append(handle.proc)
        if not stop_processes(processes):
            _logger.error("Runner process trees did not stop during host shutdown")
            raise RuntimeError("Runner process trees did not stop during host shutdown")
        self._runners.clear()

    return _cleanup_runners


async def run_host_with_windows_shutdown(host: Any) -> None:
    """Request host teardown once when its Windows shutdown endpoint is notified."""
    from omnigent.inner.windows_process_shutdown import install_shutdown_listener

    loop = asyncio.get_running_loop()
    task: asyncio.Task[None] | None = None
    shutdown_requested = False

    def request_shutdown() -> None:
        nonlocal shutdown_requested
        if shutdown_requested:
            return
        shutdown_requested = True
        if task is not None:
            task.cancel()

    def notify_shutdown() -> None:
        loop.call_soon_threadsafe(request_shutdown)

    listener = install_shutdown_listener(notify_shutdown)
    try:
        task = asyncio.create_task(host.run(), name="host-main")
        if shutdown_requested:
            task.cancel()
        await task
    except asyncio.CancelledError:
        if not shutdown_requested:
            raise
    finally:
        listener.close()


async def run_host(host: Any) -> None:
    """Run *host* with its runner pool, honouring the Windows shutdown endpoint on Windows."""
    from omnigent.host import windows_runner_pool

    with windows_runner_pool.attached(host):
        if IS_WINDOWS:
            await run_host_with_windows_shutdown(host)
        else:
            await host.run()


def with_shutdown_listener(server: Any) -> Any:
    """Make ``server.run`` drain its lifespan when Windows requests shutdown.

    :param server: A uvicorn-style server exposing ``run`` and ``should_exit``.
    :returns: *server*, with ``run`` wrapped on Windows.
    """
    if not IS_WINDOWS:
        return server
    run = server.run

    def _run(*args: Any, **kwargs: Any) -> Any:
        from omnigent.inner.windows_shutdown_cli import run_server

        return run_server(server, lambda: run(*args, **kwargs))

    server.run = _run
    return server


def stop_spawned_host_daemon_process(
    upstream: Callable[..., None], *, cli_module: Any
) -> Callable[..., None]:
    """Wrap ``cli._stop_spawned_host_daemon_process`` for Windows.

    :param upstream: The POSIX implementation.
    :param cli_module: The module object that binds the wrapper (``python -m`` safe).
    :returns: A function that closes the spawned daemon tree on Windows.
    """

    @functools.wraps(upstream)
    def _stop(spawned: Any, **kwargs: Any) -> None:
        if not cli_module.IS_WINDOWS:
            upstream(spawned, **kwargs)
            return
        from omnigent.inner.windows_process_shutdown import stop_process, stop_processes

        proc = spawned.process
        stopped = (
            stop_processes([proc], grace_seconds=30.0)
            if proc is not None
            else stop_process(spawned.pid, grace_seconds=30.0)
        )
        if not stopped:
            raise click.ClickException(f"Spawned daemon {spawned.pid} did not stop.")

    return _stop


def terminate_daemon(upstream: Callable[..., str], *, cli_module: Any) -> Callable[..., str]:
    """Wrap ``cli._terminate_daemon`` to stop a verified daemon tree on Windows.

    :param upstream: The POSIX implementation (used off Windows only).
    :param cli_module: The module object that binds the wrapper (``python -m`` safe).
    :returns: A function that pins the daemon's creation time before stopping it.
    """

    @functools.wraps(upstream)
    def _terminate(record: Any, *, force: bool, **kwargs: Any) -> str:
        cli = cli_module
        if not cli.IS_WINDOWS:
            return upstream(record, force=force, **kwargs)
        try:
            birth = psutil.Process(record.pid).create_time()
        except psutil.NoSuchProcess:
            # No live daemon was stopped, so report the record as stale, as upstream does.
            cli._delete_daemon_record(record)
            return cli._STOP_DROPPED_STALE
        except psutil.AccessDenied as exc:
            raise click.ClickException(f"Cannot verify daemon {record.pid} ownership.") from exc
        if not cli._pid_is_recorded_daemon(record):
            # Decide once: a stale record is dropped here, never signalled by POSIX code.
            if cli._pid_alive(record.pid):
                click.echo(
                    f"Skipping stale daemon record for {cli._host_display_url(record.target)!r}: "
                    f"{cli._describe_pid(record.pid)} is not this daemon (pid recycled).",
                    err=True,
                )
            cli._delete_daemon_record(record)
            return cli._STOP_DROPPED_STALE
        from omnigent.inner.windows_process_shutdown import stop_process, termination_denied

        if stop_process(record.pid, expected_create_time=birth, grace_seconds=35.0, force=force):
            cli._delete_daemon_record(record)
            return cli._STOP_TERMINATED
        if termination_denied(record.pid):
            # Still our recorded daemon, often one started as administrator: keep its record.
            raise click.ClickException(
                f"Windows does not let this account stop daemon {record.pid} for "
                f"{cli._host_display_url(record.target)!r}. Stop it from an administrator "
                "terminal, or from the account that started it."
            )
        raise click.ClickException(
            f"Daemon {record.pid} for {cli._host_display_url(record.target)!r} did not exit; "
            "retry with --force."
        )

    return _terminate
