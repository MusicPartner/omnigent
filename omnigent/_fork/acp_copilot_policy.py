"""Route every Copilot CLI (ACP) tool call through Omnigent policies (all platforms).

The logic lives in :mod:`omnigent.inner.acp_copilot_policy_hook`.
"""

# ruff: noqa: ARG001

from __future__ import annotations

from typing import Any

from omnigent._fork.patches import Patch, register

_EXECUTOR = "omnigent.inner.acp_executor"


def _assisted(wrapper: str) -> Any:
    def apply(original: Any, module: Any) -> Any:
        from omnigent.inner import acp_assisted

        return getattr(acp_assisted, wrapper)(original)

    return apply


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
    from omnigent.inner import acp_assisted, acp_copilot_policy_hook, copilot_provider

    # Also starts a routed Copilot CLI on the turn's connection model and refuses a turn
    # that tries to change the session's permission or execution mode.
    return acp_copilot_policy_hook.wrap_run_turn(
        acp_assisted.wrap_run_turn(copilot_provider.wrap_acp_run_turn(original))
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


def _session_update(original: Any, module: Any) -> Any:
    from omnigent.inner import acp_assisted

    return acp_assisted.wrap_session_update(original)


register(
    Patch(
        _EXECUTOR,
        "AcpExecutor._handle_session_update",
        _session_update,
        "85560ab3711b18e6",
        "know which execution mode the Copilot CLI is in",
    )
)
