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


def _runner_tunnel(original: Any, module: Any) -> Any:
    from omnigent.runner import fork_primary_session_exit

    return fork_primary_session_exit.wrap_serve_tunnel(original)


register(
    Patch(
        "omnigent.runner.transports.ws_tunnel.serve",
        "serve_tunnel",
        _runner_tunnel,
        "35ebe2235e467aa0",
        "drain a runner whose primary session was deleted instead of idling for an hour",
    )
)
