"""Route every Copilot CLI (ACP) tool call through Omnigent policies (all platforms).

The logic lives in :mod:`omnigent.inner.acp_copilot_policy_hook`.
"""

# ruff: noqa: ARG001

from __future__ import annotations

from typing import Any

from omnigent._fork.central_settings import registry
from omnigent._fork.patches import Patch, register
from omnigent.inner import acp_policy_server_setting
from omnigent.server.feature_flags import Feature

_EXECUTOR = "omnigent.inner.acp_executor"


def _assisted(wrapper: str) -> Any:
    def apply(original: Any, module: Any) -> Any:
        from omnigent.inner import acp_assisted

        return getattr(acp_assisted, wrapper)(original)

    return apply


def _send_text(original: Any, module: Any) -> Any:
    from omnigent.server import fork_acp_policy_host_gate

    return fork_acp_policy_host_gate.wrap_send_text(original)


register(
    Patch(
        _EXECUTOR,
        "AcpExecutor._start_process",
        _assisted("wrap_start"),
        "1ebaae178a4ac72f",
        "check Copilot CLI before assisted review",
    )
)
register(
    Patch(
        _EXECUTOR,
        "AcpExecutor.close",
        _assisted("wrap_close"),
        "567d4639786d30e7",
        "close Copilot policy gate",
    )
)
register(
    Patch(
        _EXECUTOR,
        "AcpExecutor._rpc",
        _assisted("wrap_rpc"),
        "4924dcf44392ede3",
        "select Copilot ACP permission mode",
    )
)
register(
    Patch(
        _EXECUTOR,
        "AcpExecutor._respond_to_agent_request",
        _assisted("wrap_response"),
        "9c8b798807a71527",
        "reject residual assisted permission requests once",
    )
)


def _spawn_env(original: Any, module: Any) -> Any:
    from omnigent._fork import copilot_routes, outbound_privacy
    from omnigent.inner import acp_copilot_policy_hook

    # Also points the Copilot CLI at the session's managed route (copilot_routes).
    return acp_copilot_policy_hook.wrap_build_spawn_env(
        outbound_privacy.wrap_copilot_spawn_env(copilot_routes.wrap_acp_spawn_env(original))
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
    from omnigent._fork import copilot_routes
    from omnigent.inner import acp_assisted, acp_copilot_policy_hook

    # Also starts a routed Copilot CLI on the turn's connection model and refuses a turn
    # that tries to change the session's permission or execution mode.
    return acp_copilot_policy_hook.wrap_run_turn(
        acp_assisted.wrap_run_turn(copilot_routes.wrap_acp_run_turn(original))
    )


register(
    Patch(
        _EXECUTOR,
        "AcpExecutor.run_turn",
        _run_turn,
        "e1285e13d9888f8a",
        "stop a Copilot turn whose policy hook file the agent deleted or changed",
    )
)
register(
    Patch(
        _EXECUTOR,
        "AcpExecutor._decide_permission",
        _decide_permission,
        "87da481aea95c6d6",
        "name a hook-forced Copilot request plainly and let policy settle read-only calls",
    )
)


def _send(original: Any, module: Any) -> Any:
    from omnigent.inner import acp_assisted

    return acp_assisted.wrap_send(original)


register(
    Patch(
        _EXECUTOR,
        "AcpExecutor._send",
        _send,
        "24dc9311bc6bca1b",
        "refuse a Copilot prompt that starts with a command that changes the session's modes",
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
        title="Copilot CLI tool calls to policies",
        description=(
            "Send every Copilot CLI (ACP) tool call to tool-call policies. Enforced on or off "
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
