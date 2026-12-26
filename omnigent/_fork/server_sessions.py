"""Session lifecycle wrappers on the server and the runner (every platform)."""

# ruff: noqa: ARG001

from __future__ import annotations

from typing import Any

from omnigent._fork.patches import Patch, register


def _launch_runner_on_host(original: Any, module: Any) -> Any:
    from omnigent.server import fork_archived_runner_stop

    return fork_archived_runner_stop.wrap_launch_runner_on_host(original)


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
        "d34a69797249d8fc",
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


def _automatic_approval_launch_args(original: Any, module: Any) -> Any:
    def launch_args(body: Any, *, smart_routing: bool, **kwargs: Any) -> Any:
        # An opt-out that also names ``terminal_launch_args: null`` asks for Manual: New Chat
        # sends it for an untouched picker of an agent whose file it can't see. The original
        # keeps a mode the file names, and a plain opt-out still changes nothing.
        manual = smart_routing or (
            body.automatic_approval is False and "terminal_launch_args" in body.model_fields_set
        )
        return original(body, smart_routing=manual, **kwargs)

    return launch_args


def _fork_conversation(original: Any, module: Any) -> Any:
    def fork_conversation(
        store: Any, source_conversation_id: str, *args: Any, **kwargs: Any
    ) -> Any:
        from omnigent.factory.role_launch import role_requires_approval
        from omnigent.native.permission_modes import PERMISSION_LAUNCH_ARGS
        from omnigent.server.routes._sessions.helpers import _claude_args_without_permission_mode
        from omnigent.util.claude_launch_args import without_claude_session_id_arg

        # A Claude Code permission pick on a same-agent fork changes the source's mode only.
        # Without this the pick replaces every launch arg, restrictions included.
        mode_args: list[str] = kwargs.get("override_terminal_launch_args") or []
        if (
            kwargs.get("copy_terminal_launch_args", True)
            and not kwargs.get("continue_source")
            and mode_args in PERMISSION_LAUNCH_ARGS["claude-native"].values()
        ):
            source = store.get_conversation(source_conversation_id)
            # A Factory role's fork gets the server's own safe args instead.
            if (
                source
                and source.terminal_launch_args
                and not role_requires_approval(source.labels)
            ):
                kept = _claude_args_without_permission_mode(
                    without_claude_session_id_arg(source.terminal_launch_args)
                )
                end = kept.index("--") if "--" in kept else len(kept)
                kwargs["override_terminal_launch_args"] = [*kept[:end], *mode_args, *kept[end:]]
        return original(store, source_conversation_id, *args, **kwargs)

    return fork_conversation


register(
    Patch(
        "omnigent.stores.conversation_store.sqlalchemy_store",
        "SqlAlchemyConversationStore.fork_conversation",
        _fork_conversation,
        "ab45ec6b15ecec0e",
        "keep a Claude Code source's launch args when a fork picks a permission mode",
    )
)


register(
    Patch(
        "omnigent.server.routes._sessions.orchestration",
        "_automatic_approval_launch_args",
        _automatic_approval_launch_args,
        "914631653708fdb1",
        "start New Chat's untouched Manual in Manual, unless its agent names a mode",
    )
)
