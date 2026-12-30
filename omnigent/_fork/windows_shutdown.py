"""Windows process-shutdown wrappers for the CLI and the host process."""

# ruff: noqa: ARG001

from __future__ import annotations

from typing import Any

from omnigent._fork.patches import Patch, register
from omnigent._platform import IS_WINDOWS


def _stop_spawned_daemon(original: Any, module: Any) -> Any:
    from omnigent.host import windows_daemon

    return windows_daemon.stop_spawned_host_daemon_process(original, cli_module=module)


def _terminate_daemon(original: Any, module: Any) -> Any:
    from omnigent.host import windows_daemon

    return windows_daemon.terminate_daemon(original, cli_module=module)


def _shutdown_command(original: Any, module: Any) -> Any:
    from omnigent.inner.windows_shutdown_cli import register_shutdown_command

    register_shutdown_command(original)
    return original


def _cleanup_runners(original: Any, module: Any) -> Any:
    from omnigent.host import windows_daemon

    return windows_daemon.cleanup_runners(original)


def _stop_runner_proc(original: Any, module: Any) -> Any:
    from omnigent.host.runner_process_stop import windows_runner_stop

    return windows_runner_stop(original)


def _run_host_with_shutdown(original: Any, module: Any) -> Any:
    from omnigent.host import windows_daemon

    return windows_daemon.run_host_with_windows_shutdown


def _server_run(original: Any, module: Any) -> Any:
    def run(self: Any, *args: Any, **kwargs: Any) -> Any:
        parent_run = super(module.ShutdownSignalingServer, self).run
        if not IS_WINDOWS:
            return parent_run(*args, **kwargs)
        from omnigent.inner.windows_shutdown_cli import run_server

        return run_server(self, lambda: parent_run(*args, **kwargs))

    return run


def _sweep_gone_session_runners(original: Any, module: Any) -> Any:
    import sys

    from omnigent.host import windows_gone_session_runners

    return windows_gone_session_runners.wrap_session_recovery_loop(
        original, is_windows=lambda: sys.platform == "win32"
    )


def _record_harness_group_leader(original: Any, module: Any) -> Any:
    from omnigent.inner import _windows_shutdown

    return _windows_shutdown.record_spawned_group_leader(original, module)


def _terminate_tree(original: Any, module: Any) -> Any:
    from omnigent.inner import _windows_shutdown

    return _windows_shutdown.wrap_terminate_tree(original, module)


register(
    Patch(
        "omnigent.inner._proc",
        "terminate_tree",
        _terminate_tree,
        "c354f515f9b0e82f",
        "ask a harness process group on Windows to stop before it is terminated",
    )
)
register(
    Patch(
        "omnigent.cli",
        "_stop_spawned_host_daemon_process",
        _stop_spawned_daemon,
        "ab6a28512ad159f0",
        "close the spawned daemon process tree on Windows",
    )
)
register(
    Patch(
        "omnigent.cli",
        "_terminate_daemon",
        _terminate_daemon,
        "b1ebc920e8190bb9",
        "stop a verified daemon tree on Windows",
    )
)
register(
    Patch(
        "omnigent.cli",
        "_internal",
        _shutdown_command,
        None,
        "expose the hidden windows-shutdown command on the internal group",
    )
)
register(
    Patch(
        "omnigent.host.connect",
        "HostProcess._cleanup_runners",
        _cleanup_runners,
        "e965dee5e6aa8b46",
        "stop runner process trees on Windows host shutdown",
    )
)
register(
    Patch(
        "omnigent.host.connect",
        "HostProcess._stop_runner_proc",
        _stop_runner_proc,
        "7e90712e0a567597",
        "route runner stops through the Windows process-tree shutdown",
    )
)
register(
    Patch(
        "omnigent.host.connect",
        "_run_host_with_windows_shutdown",
        _run_host_with_shutdown,
        None,
        "export the Windows host shutdown runner",
        create=True,
    )
)
register(
    Patch(
        "omnigent.server.graceful_shutdown",
        "ShutdownSignalingServer.run",
        _server_run,
        None,
        "drain the server lifespan when Windows requests shutdown",
        create=True,
    )
)
register(
    Patch(
        "omnigent.host.connect",
        "HostProcess._session_recovery_loop",
        _sweep_gone_session_runners,
        "89f9ebfe5f5c10aa",
        "stop runners whose session the server no longer has",
    )
)
register(
    Patch(
        "omnigent.runtime.harnesses.process_manager",
        "HarnessProcessManager._spawn_harness_process",
        _record_harness_group_leader,
        "859c4323e4209def",
        "let terminate_tree send CTRL_BREAK only to the harness group it spawned",
    )
)
