"""Route every Copilot CLI (ACP) tool call through Omnigent policies (all platforms).

The logic lives in :mod:`omnigent.inner.acp_copilot_policy_hook`.
"""

# ruff: noqa: ARG001

from __future__ import annotations

from typing import Any

from omnigent._fork.patches import Patch, register

_EXECUTOR = "omnigent.inner.acp_executor"


def _spawn_env(original: Any, module: Any) -> Any:
    from omnigent._fork import outbound_privacy
    from omnigent.inner import acp_copilot_policy_hook, copilot_provider

    # Also points the Copilot CLI at a project's managed connection (harness_connections).
    return acp_copilot_policy_hook.wrap_build_spawn_env(
        outbound_privacy.wrap_copilot_spawn_env(copilot_provider.wrap_acp_spawn_env(original))
    )


def _decide_permission(original: Any, module: Any) -> Any:
    from omnigent.inner import acp_copilot_policy_hook

    return acp_copilot_policy_hook.wrap_decide_permission(original)


register(
    Patch(
        _EXECUTOR,
        "AcpExecutor._build_spawn_env",
        _spawn_env,
        "c40f216c0607163d",
        "ask for every Copilot CLI tool call so each one reaches TOOL_CALL policies",
    )
)


def _run_turn(original: Any, module: Any) -> Any:
    from omnigent.inner import acp_copilot_policy_hook, copilot_provider

    # Also starts a routed Copilot CLI on the turn's connection model.
    return acp_copilot_policy_hook.wrap_run_turn(copilot_provider.wrap_acp_run_turn(original))


register(
    Patch(
        _EXECUTOR,
        "AcpExecutor.run_turn",
        _run_turn,
        "6fe24556642f868c",
        "stop a Copilot turn whose policy hook file the agent deleted or changed",
    )
)
register(
    Patch(
        _EXECUTOR,
        "AcpExecutor._decide_permission",
        _decide_permission,
        "61e72a6ceda6f709",
        "name a hook-forced Copilot request plainly and let policy settle read-only calls",
    )
)
