"""Route every Copilot CLI (ACP) tool call through Omnigent policies (all platforms).

The logic lives in :mod:`omnigent.inner.acp_copilot_policy_hook`.
"""

# ruff: noqa: ARG001

from __future__ import annotations

import functools
import json
from contextvars import ContextVar
from typing import Any

from omnigent import _platform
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
from omnigent.runtime.tool_events import APPROVAL_MARK, POWERSHELL_MARK

_EXECUTOR = "omnigent.inner.acp_executor"
# The mark that came with the call this request asks the policies about.
_approval_mark: ContextVar[str | None] = ContextVar("approval_mark", default=None)


def _close(original: Any, module: Any) -> Any:
    from omnigent._fork.copilot_routes import wrap_acp_close
    from omnigent.inner import acp_assisted

    return wrap_acp_close(acp_assisted.wrap_close(original))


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
    from omnigent._fork.copilot_routes import wrap_acp_launch
    from omnigent.inner import acp_copilot_policy_hook

    return wrap_acp_launch(acp_copilot_policy_hook.wrap_sandbox_launch(original))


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


def _take_mark(original: Any, module: Any) -> Any:
    @functools.wraps(original)
    def build(phase: Any, data: Any, event: Any, **options: Any) -> Any:
        # Out of the data: the card shows that, and only the policies are to see the second one.
        marks = data if isinstance(data, dict) else {}
        mark = marks.pop(APPROVAL_MARK, None)
        _approval_mark.set(mark if isinstance(mark, str) else None)
        powershell = marks.pop(POWERSHELL_MARK, None) is True
        context = original(phase, data, event, **options)
        if powershell and phase == module.Phase.TOOL_CALL:
            context.content[POWERSHELL_MARK] = True
        return context

    return build


def _mark_powershell(original: Any, module: Any) -> Any:
    """Tell policies the shell of a Copilot command: ACP names it ``sys_os_shell`` everywhere."""

    @functools.wraps(original)
    async def evaluate(self: Any, phase: str, data: dict[str, Any]) -> Any:
        if (
            _platform.IS_WINDOWS
            and phase == "PHASE_TOOL_CALL"
            and data.get("name") == "sys_os_shell"
        ):
            from omnigent.inner.acp_executor import AcpExecutor
            from omnigent.inner.copilot_cli_agent import drives_copilot_cli

            if isinstance(self._executor, AcpExecutor) and drives_copilot_cli(self._executor):
                data = {**data, POWERSHELL_MARK: True}
        return await original(self, phase, data)

    return evaluate


register(
    Patch(
        "omnigent.runtime.harnesses._executor_adapter",
        "ExecutorAdapter._stable_policy_evaluator",
        _mark_powershell,
        "670e4a3bbace4a6e",
        "read a Copilot ACP command on Windows as PowerShell, also with an unknown host shell",
        layer=1,
    )
)


def _tell_of_approval(original: Any, module: Any) -> Any:
    """Tell a person's approval from a plain ALLOW, after which Copilot may still ask."""
    from omnigent._wrapper_labels import COPILOT_NATIVE_WRAPPER_VALUE, WRAPPER_LABEL_KEY

    @functools.wraps(original)
    def respond(phase: Any, result: Any, engine: Any, *, approved: bool, **options: Any) -> Any:
        response = original(phase, result, engine, approved=approved, **options)
        body = json.loads(bytes(response.body))
        if not approved or body.get("result") != "POLICY_ACTION_ALLOW":
            return response
        told: dict[str, Any] = {}
        mark = _approval_mark.get()
        if engine.labels.get(WRAPPER_LABEL_KEY) == COPILOT_NATIVE_WRAPPER_VALUE:
            told["approved"] = True
            if result.data is not None:
                told["data"] = result.data
        # The person said yes to the arguments the policy changed, not to those that would run.
        if mark is not None and result.data is None:
            told["data"] = {APPROVAL_MARK: mark}
        if not told:
            return response
        content = json.dumps({**body, **told})
        return type(response)(content=content, media_type=response.media_type)

    return respond


register(
    Patch(
        "omnigent.server.routes._sessions.helpers",
        "_build_evaluation_context",
        _take_mark,
        "c3c891764e3e92ed",
        "keep the marks of a call out of its arguments, and the approval mark from policies",
        layer=1,
    )
)
register(
    Patch(
        "omnigent.server.routes.sessions.routes_hooks",
        "_native_ask_verdict_response",
        _tell_of_approval,
        "a2d6a07018beaa9c",
        "a call a person approved on a policy card is not asked again by Copilot",
    )
)
registry.register(
    registry.CentralSetting(
        name=acp_policy_server_setting.SETTING_NAME,
        title="Check all Copilot ACP tool calls",
        description=(
            "Policies check every tool call of Copilot ACP, not only those it asks you to approve."
        ),
        default_value=False,
        allowed_values=(True, False),
        applies=registry.APPLIES_NEW_SESSIONS,
        capability=acp_policy_server_setting.CAP_HOST_SETTING,
        env_var=acp_policy_server_setting.STAMP_ENV_VAR,
        pin_config=("acp_policy", "all_tools"),
        order=20,
    )
)
