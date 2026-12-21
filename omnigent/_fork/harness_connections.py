"""Route SDK harness sessions through a project's managed connection (all platforms).

The logic lives in :mod:`omnigent.runner.harness_connection` (runner side),
:mod:`omnigent.inner.copilot_provider` (Copilot SDK harness side) and
:mod:`omnigent.inner.sdk_connection_handoff` (Claude SDK and Codex SDK harness side).
The Copilot CLI
agent's environment is a launch contributor below, composed by ``launch_stages``.
"""

# ruff: noqa: ARG001

from __future__ import annotations

from typing import Any

from omnigent._fork.patches import Patch, register
from omnigent.runtime.launch_contributions import (
    LaunchContribution,
    LaunchContributor,
    LaunchRequest,
    LaunchStage,
    register_launch_contributor,
)

_RUNNER_APP = "omnigent.runner.app"


def _parse_envelope(original: Any, module: Any) -> Any:
    from omnigent.runner import harness_connection

    return harness_connection.wrap_parse_envelope(original)


def _ensure_router(original: Any, module: Any) -> Any:
    from omnigent.runner import harness_connection

    return harness_connection.wrap_ensure_router(original)


def _forget(original: Any, module: Any) -> Any:
    from omnigent.runner import harness_connection

    return harness_connection.wrap_forget(original)


def _build_executor(original: Any, module: Any) -> Any:
    from omnigent.inner import copilot_provider

    return copilot_provider.wrap_build_copilot_executor(original)


register(
    Patch(
        _RUNNER_APP,
        "parse_runner_session_init_envelope",
        _parse_envelope,
        "20bb5955d4db3c23",
        "remember whether a session init routes Copilot through a managed connection",
    )
)
register(
    Patch(
        _RUNNER_APP,
        "_ensure_session_subagent_router",
        _ensure_router,
        "6f4afe8cb1bc938f",
        "fetch a routed Copilot session's managed connection key at session init",
    )
)
register(
    Patch(
        _RUNNER_APP,
        "forget_session_routing_class",
        _forget,
        "110bcdc55bdddf1f",
        "drop a closed session's Copilot connection",
    )
)


def _launch_contribution(request: LaunchRequest) -> LaunchContribution | None:
    from omnigent.inner import copilot_provider
    from omnigent.runner import harness_connection

    if request.stage is LaunchStage.AGENT_PROCESS:
        return copilot_provider.acp_spawn_contribution(request)
    return harness_connection.spawn_contribution(request)


register_launch_contributor(
    LaunchContributor(
        "managed-connection",
        200,
        frozenset({LaunchStage.WORKER_SPAWN, LaunchStage.AGENT_PROCESS}),
        _launch_contribution,
    )
)


def _build_claude_sdk_executor(original: Any, module: Any) -> Any:
    from omnigent.inner import sdk_connection_handoff

    return sdk_connection_handoff.wrap_build_claude_sdk_executor(original)


def _claude_settings_payload(original: Any, module: Any) -> Any:
    from omnigent.inner import sdk_connection_handoff

    return sdk_connection_handoff.wrap_claude_settings_payload(original)


def _build_codex_executor(original: Any, module: Any) -> Any:
    from omnigent.inner import sdk_connection_handoff

    return sdk_connection_handoff.wrap_build_codex_executor(original)


register(
    Patch(
        "omnigent.inner.copilot_harness",
        "_build_copilot_executor",
        _build_executor,
        "1750ae9d7dec48c6",
        "run a Copilot SDK session on its project's managed connection (BYOK provider)",
    )
)
register(
    Patch(
        "omnigent.inner.claude_sdk_harness",
        "_build_claude_sdk_executor",
        _build_claude_sdk_executor,
        "fac059d0e414a32b",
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
        "omnigent.inner.codex_harness",
        "_build_codex_executor",
        _build_codex_executor,
        "6e89441914ac3298",
        "run a Codex SDK session on its project's managed connection",
    )
)
