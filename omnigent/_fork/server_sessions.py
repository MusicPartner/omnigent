"""Session lifecycle wrappers on the server and the runner (every platform)."""

# ruff: noqa: ARG001

from __future__ import annotations

from typing import Any

from omnigent._fork.patches import Patch, register


def _launch_runner_on_host(original: Any, module: Any) -> Any:
    from omnigent.server import fork_archived_runner_stop

    return fork_archived_runner_stop.wrap_launch_runner_on_host(original)


def _workspace_sharers(original: Any, module: Any) -> Any:
    from omnigent.stores import windows_workspace_sharers

    return windows_workspace_sharers.wrap_has_other_live_session_in_workspace(original, module)


register(
    Patch(
        "omnigent.stores.conversation_store.sqlalchemy_store",
        "SqlAlchemyConversationStore.has_other_live_session_in_workspace",
        _workspace_sharers,
        "d0c7fe790307c7bd",
        "bound the Windows shared-worktree check by real sharers, not every session on the host",
    )
)
register(
    Patch(
        "omnigent.server.routes.sessions",
        "_launch_runner_on_host",
        _launch_runner_on_host,
        "6f61c41c42fb56f3",
        "stop a runner relaunched for an archived session instead of idling for an hour",
    )
)


def _create_sessions_router(original: Any, module: Any) -> Any:
    from omnigent.server.routes.sessions import fork_routes_wake

    return fork_routes_wake.wrap_create_sessions_router(original)


register(
    Patch(
        "omnigent.server.routes.sessions",
        "create_sessions_router",
        _create_sessions_router,
        "4c5a2f68ef0417a1",
        "mount the route that wakes a sleeping session's runner without a message",
    )
)


def _runner_tunnel(original: Any, module: Any) -> Any:
    from omnigent.runner import fork_primary_session_exit

    return fork_primary_session_exit.wrap_serve_tunnel(original)


register(
    Patch(
        "omnigent.runner.transports.ws_tunnel.serve",
        "serve_tunnel",
        _runner_tunnel,
        "902a95a966cd1516",
        "drain a runner whose primary session was deleted instead of idling for an hour",
    )
)


def _spec_resolve_error_detail(original: Any, module: Any) -> Any:
    from omnigent.runner import fork_missing_agent_log

    return fork_missing_agent_log.wrap_spec_resolve_error_detail(module, original)


register(
    Patch(
        "omnigent.runner.app",
        "_spec_resolve_error_detail",
        _spec_resolve_error_detail,
        "3a8a798f5292fcd8",
        "log a deleted session's missing agent as one line instead of a traceback",
    )
)


def _record_host_registry(original: Any, module: Any) -> Any:
    from omnigent.server import windows_host_shell

    return windows_host_shell.wrap_registry_init(original)


def _record_shell_dialect(original: Any, module: Any) -> Any:
    from omnigent.server import windows_host_shell

    return windows_host_shell.wrap_build_policy_engine(original)


def _advertise_host_capabilities(original: Any, module: Any) -> Any:
    from omnigent._fork.server_runner_settings import advertise_capability
    from omnigent.inner.windows_os_shell import runs_powershell
    from omnigent.policies.windows_host_dialect import CAP_OS_SHELL_POWERSHELL

    advertise_capability(original)
    if runs_powershell() and CAP_OS_SHELL_POWERSHELL not in original:
        original.append(CAP_OS_SHELL_POWERSHELL)
    return original


register(
    Patch(
        "omnigent.server.host_registry",
        "HostRegistry.__init__",
        _record_host_registry,
        "3a3108d91fb1a1ba",
        "let policies find a session's host to tell its shell dialect",
    )
)
register(
    Patch(
        "omnigent.runtime.policies.builder",
        "build_policy_engine",
        _record_shell_dialect,
        "cb19e9c516046d72",
        "record whether a session's built-in OS shell runs PowerShell",
    )
)
register(
    Patch(
        "omnigent.host.frames",
        "HOST_CAPABILITIES",
        _advertise_host_capabilities,
        None,
        "advertise that this host stamps the server's Azure DevOps Server config and ACP "
        "all-tools setting into runners, and on Windows that its OS shell runs PowerShell",
    )
)
