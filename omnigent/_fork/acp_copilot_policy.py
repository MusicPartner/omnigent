"""Route every Copilot CLI (ACP) tool call through Omnigent policies (all platforms).

The logic lives in :mod:`omnigent.inner.acp_copilot_policy_hook`.
"""

# ruff: noqa: ARG001

from __future__ import annotations

from typing import Any

from omnigent._fork.central_settings import registry
from omnigent._fork.patches import Patch, register, replaces_upstream
from omnigent.inner import acp_policy_server_setting
from omnigent.runtime.launch_contributions import (
    LaunchContribution,
    LaunchContributor,
    LaunchRequest,
    LaunchStage,
    register_launch_contributor,
)
from omnigent.server.feature_flags import Feature

_EXECUTOR = "omnigent.inner.acp_executor"


def _close(original: Any, module: Any) -> Any:
    from omnigent.inner import acp_assisted

    return acp_assisted.wrap_close(original)


def _send_text(original: Any, module: Any) -> Any:
    from omnigent.server import fork_acp_policy_host_gate

    return fork_acp_policy_host_gate.wrap_send_text(original)


register(
    Patch(
        _EXECUTOR,
        "AcpExecutor.close",
        _close,
        "567d4639786d30e7",
        "close Copilot policy gate",
    )
)


@replaces_upstream
def _decide_permission(original: Any, module: Any) -> Any:
    from omnigent.inner import acp_copilot_policy_hook

    return acp_copilot_policy_hook.wrap_decide_permission(original)


def _hook_contribution(request: LaunchRequest) -> LaunchContribution | None:
    from omnigent.inner import acp_copilot_policy_hook

    return acp_copilot_policy_hook.spawn_contribution(request)


# Asks for every Copilot CLI tool call so each one reaches TOOL_CALL policies.
register_launch_contributor(
    LaunchContributor(
        "copilot-cli-policy-hook", 400, frozenset({LaunchStage.AGENT_PROCESS}), _hook_contribution
    )
)


register(
    Patch(
        _EXECUTOR,
        "AcpExecutor._decide_permission",
        _decide_permission,
        "a3866af3211d9632",
        "decide an ACP permission request by the tool-event port; policy settles read-only calls",
    )
)


def _sandbox_launch(original: Any, module: Any) -> Any:
    from omnigent.inner import acp_copilot_policy_hook

    return acp_copilot_policy_hook.wrap_sandbox_launch(original)


register(
    Patch(
        _EXECUTOR,
        "AcpExecutor._sandbox_launch",
        _sandbox_launch,
        "c6b5d19c3708efad",
        "load the Copilot policy hook as a plugin of the session",
    )
)


def _permission_outcome(original: Any, module: Any) -> Any:
    from omnigent.inner import acp_policy_feedback

    return acp_policy_feedback.wrap_permission_outcome(original, module.AcpExecutor)


register(
    Patch(
        _EXECUTOR,
        "AcpExecutor._permission_outcome",
        _permission_outcome,
        "ccc04f0293ed0bf7",
        "tell the agent why an unattended session's policy rejected its call",
    )
)


register(
    Patch(
        "omnigent.server.host_registry",
        "HostRegistry.send_text",
        _send_text,
        "3d448b427d86cc64",
        "refuse ACP launches to hosts that cannot apply the server's acp_policy.all_tools",
    )
)
registry.register(
    registry.CentralSetting(
        name=acp_policy_server_setting.SETTING_NAME,
        title="Copilot ACP tool calls to policies",
        description=(
            "Send every Copilot ACP tool call to tool-call policies. Enforced on or off "
            "for all runners; host decides keeps each host's own setting."
        ),
        feature=Feature.ACP_POLICY_ALL_TOOLS,
        default_value=False,
        allowed_values=(True, False),
        applies=registry.APPLIES_NEW_SESSIONS,
        capability=acp_policy_server_setting.CAP_HOST_SETTING,
        env_var=acp_policy_server_setting.STAMP_ENV_VAR,
        pin_config=("acp_policy", "all_tools"),
        resolve=registry.resolve_enforced_or_local,
        order=20,
    )
)
