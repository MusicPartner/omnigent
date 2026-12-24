"""Copilot CLI over ACP: permission and execution modes around the shared ACP executor.

The modes live in :mod:`omnigent.inner.copilot_cli_modes`, the managed route in
:mod:`omnigent._fork.copilot_routes`. A turn is also checked against the policy hook of
:mod:`omnigent.inner.acp_copilot_policy_hook`, the outermost wrapper around it.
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

_EXECUTOR = "omnigent.inner.acp_executor"


def _modes(wrapper: str) -> Any:
    def apply(original: Any, module: Any) -> Any:
        from omnigent.inner import copilot_cli_modes

        return getattr(copilot_cli_modes, wrapper)(original)

    return apply


def _run_turn(original: Any, module: Any) -> Any:
    from omnigent._fork import copilot_routes
    from omnigent.inner import acp_copilot_policy_hook, copilot_cli_modes

    # Also starts a routed Copilot CLI on the turn's connection model and refuses a turn
    # that tries to change the session's permission or execution mode.
    return acp_copilot_policy_hook.wrap_run_turn(
        copilot_cli_modes.wrap_run_turn(copilot_routes.wrap_acp_run_turn(original))
    )


def _modes_contribution(request: LaunchRequest) -> LaunchContribution | None:
    from omnigent.inner import copilot_cli_modes

    return copilot_cli_modes.spawn_contribution(request)


# Runs before the policy hook's contributor, which reads whether this spawn is gated.
register_launch_contributor(
    LaunchContributor(
        "copilot-cli-modes", 390, frozenset({LaunchStage.AGENT_PROCESS}), _modes_contribution
    )
)

for _attr, _factory, _fingerprint, _why in (
    (
        "AcpExecutor._start_process",
        _modes("wrap_start"),
        "1ebaae178a4ac72f",
        "check Copilot CLI before assisted review",
    ),
    (
        "AcpExecutor._rpc",
        _modes("wrap_rpc"),
        "4924dcf44392ede3",
        "select Copilot ACP permission mode",
    ),
    (
        "AcpExecutor._respond_to_agent_request",
        _modes("wrap_response"),
        "feee0e85d4630b9e",
        "reject residual assisted permission requests once",
    ),
    (
        "AcpExecutor.run_turn",
        _run_turn,
        "e4bac4e93df01f62",
        "stop a Copilot turn whose policy hook file the agent deleted or changed",
    ),
    (
        "AcpExecutor._send",
        _modes("wrap_send"),
        "24dc9311bc6bca1b",
        "refuse a Copilot prompt that starts with a command that changes the session's modes",
    ),
):
    register(Patch(_EXECUTOR, _attr, _factory, _fingerprint, _why))
