"""Route SDK harness sessions through a project's managed connection (all platforms).

The logic lives in :mod:`omnigent.runner.harness_connection` (runner side),
:mod:`omnigent.inner.copilot_provider` (the Copilot handoff) and
:mod:`omnigent.inner.sdk_connection_handoff` (Claude SDK and Codex SDK harness side).
The connection is a route source for the session init (``omnigent.model_routes``) and a
launch contributor for the harness spawn; the Copilot CLI's environment, over ACP and in the
native terminal, is wired in :mod:`omnigent._fork.copilot_routes`.
"""

# ruff: noqa: ARG001

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from omnigent._fork.copilot_native_launch import current_launch, prepare_launch
from omnigent._fork.patches import Patch, register
from omnigent.model_routes import PreparedRoute, RouteRequest, register_route_source
from omnigent.runtime.launch_contributions import (
    LaunchContribution,
    LaunchContributor,
    LaunchRequest,
    LaunchStage,
    register_launch_contributor,
)


class ManagedConnectionRoutes:
    """The managed connection as a route source; the runner module loads on first use."""

    id = "managed-connection"

    async def can_route(self, harness: str | None, server_client: Any) -> bool:
        from omnigent._fork.project_connection_runner import server_may_have_connections
        from omnigent.runner import harness_connection

        return harness_connection.runs_managed(harness) and await server_may_have_connections(
            server_client
        )

    def merged_labels(self, known: Mapping[str, str], new: Mapping[str, str]) -> Mapping[str, str]:
        from omnigent._fork.project_connection_runner import with_known_rule

        return with_known_rule(known, new)

    async def labels_at_turn(
        self,
        labels: Mapping[str, str],
        turn: Mapping[str, Any],
        read: Callable[[], Awaitable[Mapping[str, str] | None]],
    ) -> Mapping[str, str]:
        from omnigent._fork.project_connection_runner import labels_with_rule_of_turn

        return await labels_with_rule_of_turn(labels, turn, read)

    async def prepare(self, request: RouteRequest) -> PreparedRoute | None:
        from omnigent.runner import harness_connection

        return await harness_connection.prepare_route(request)


register_route_source(ManagedConnectionRoutes())


def _contribution(request: LaunchRequest) -> LaunchContribution | None:
    from omnigent.runner import harness_connection

    if request.stage is LaunchStage.NATIVE_SESSION:
        return harness_connection.native_contribution(request)
    return harness_connection.spawn_contribution(request)


register_launch_contributor(
    LaunchContributor(
        "managed-connection",
        200,
        frozenset({LaunchStage.WORKER_SPAWN, LaunchStage.NATIVE_SESSION}),
        _contribution,
    )
)


async def _prepare_native_copilot(session_id: str, server_client: Any, agent_spec: Any) -> None:
    from omnigent._fork.project_connection_copilot import native_copilot_route

    launch = current_launch.get()
    launch.route = await native_copilot_route(session_id, server_client, launch.session)


prepare_launch(_prepare_native_copilot)


def _build_executor(original: Any, module: Any) -> Any:
    from omnigent.inner import copilot_provider

    return copilot_provider.wrap_build_copilot_executor(original)


def _build_claude_sdk_executor(original: Any, module: Any) -> Any:
    from omnigent.inner import sdk_connection_handoff

    return sdk_connection_handoff.wrap_build_claude_sdk_executor(original)


def _claude_settings_payload(original: Any, module: Any) -> Any:
    from omnigent.inner import sdk_connection_handoff

    return sdk_connection_handoff.wrap_claude_settings_payload(original)


def _claude_client_start(original: Any, module: Any) -> Any:
    from omnigent.inner import sdk_connection_handoff

    return sdk_connection_handoff.wrap_claude_client_start(original)


def _claude_user_settings(original: Any, module: Any) -> Any:
    from omnigent.inner import sdk_connection_handoff

    return sdk_connection_handoff.wrap_claude_user_settings(original)


def _build_codex_executor(original: Any, module: Any) -> Any:
    from omnigent.inner import sdk_connection_handoff

    return sdk_connection_handoff.wrap_build_codex_executor(original)


def _runner_wrapper(name: str) -> Any:
    def factory(original: Any, module: Any) -> Any:
        from omnigent.runner import harness_connection

        return getattr(harness_connection, name)(original)

    return factory


register(
    Patch(
        "omnigent.runner.tool_dispatch",
        "_execute_os_env_tool",
        _runner_wrapper("wrap_execute_os_env_tool"),
        "f59bb73a251e2905",
        "say which session a sandboxed tool's model access is for",
    )
)
register(
    Patch(
        "omnigent.runner.app",
        "register_model_option_routes",
        _runner_wrapper("wrap_register_routes"),
        "46ce61e53bb1e696",
        "say which session a sandboxed terminal's model access is for",
        layer=1,
    )
)
register(
    Patch(
        "omnigent.runtime.workflow",
        "claude_terminal_model_access",
        _runner_wrapper("wrap_claude_terminal_model_access"),
        "9a46d2c7fbbfe794",
        "a Claude SDK session's sandboxed tools and terminals use its project's connection",
    )
)
register(
    Patch(
        "omnigent.inner.copilot_harness",
        "_build_copilot_executor",
        _build_executor,
        "a71bd7089a61b7e1",
        "run a Copilot SDK session on its project's managed connection (BYOK provider)",
    )
)
register(
    Patch(
        "omnigent.inner.claude_sdk_harness",
        "_build_claude_sdk_executor",
        _build_claude_sdk_executor,
        "8065a0f4e1853b89",
        "run a Claude SDK session on its project's managed connection",
    )
)
register(
    Patch(
        "omnigent.inner.claude_sdk_executor",
        "_claude_settings_payload",
        _claude_settings_payload,
        "9d705252ea6b7f0b",
        "pin a routed Claude SDK session's endpoint over any user settings file",
    )
)
register(
    Patch(
        "omnigent.inner.claude_sdk_executor",
        "ClaudeSDKExecutor._get_or_create_client_state",
        _claude_client_start,
        "4a58bb902df80aa8",
        "a routed Claude SDK session's settings, which can hold a key, are in a private file",
    )
)
register(
    Patch(
        "omnigent.inner.claude_sdk_executor",
        "_claude_user_settings_env_with_sources",
        _claude_user_settings,
        "9333baa755ad1480",
        "a routed Claude SDK worker takes no credentials from the host's Claude settings",
        layer=1,
    )
)
register(
    Patch(
        "omnigent.inner.codex_harness",
        "_build_codex_executor",
        _build_codex_executor,
        "6e89441914ac3298",
        "run a Codex SDK session on its project's managed connection",
    )
)
