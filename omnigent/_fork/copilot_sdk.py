"""Copilot SDK 2 registrations: launch settings, permission decisions and child accounting.

The session itself lives in :mod:`omnigent.inner.copilot_sdk_session`.
"""

from __future__ import annotations

import functools
import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from omnigent._fork.copilot_modes import PERMISSION_MODES
from omnigent._fork.patches import Patch, register
from omnigent.runtime.launch_contributions import (
    LaunchContribution,
    LaunchContributor,
    LaunchRequest,
    LaunchStage,
    register_launch_contributor,
)

if TYPE_CHECKING:
    from copilot import PermissionRequest, PermissionRequestResult
    from copilot.session import PermissionInvocation

    from omnigent.inner.copilot_executor import CopilotExecutor

logger = logging.getLogger("omnigent.inner.copilot_executor")


def _permission_mode_contribution(request: LaunchRequest) -> LaunchContribution | None:
    if request.harness == "copilot" and request.spec is not None:
        if permission_mode := request.spec.executor.config.get("permission_mode"):
            return LaunchContribution(
                env={"HARNESS_COPILOT_PERMISSION_MODE": str(permission_mode)}
            )
    return None


register_launch_contributor(
    LaunchContributor(
        "copilot-permission-mode",
        100,
        frozenset({LaunchStage.WORKER_SPAWN}),
        _permission_mode_contribution,
    )
)


def _cli_route_contribution(request: LaunchRequest) -> LaunchContribution | None:
    from omnigent._fork import copilot_routes

    return copilot_routes.acp_spawn_contribution(request)


# Points a Copilot CLI ACP agent at the session's managed route.
register_launch_contributor(
    LaunchContributor(
        "copilot-cli-route", 250, frozenset({LaunchStage.AGENT_PROCESS}), _cli_route_contribution
    )
)


async def _decide_permission(
    self: CopilotExecutor,
    request: PermissionRequest,
    _invocation: PermissionInvocation,
    name: str,
    args: dict[str, object],
) -> PermissionRequestResult:
    from copilot.rpc import PermissionDecisionApproveOnce, PermissionDecisionReject

    sdk = self._sdk
    # Stage 1 — hard policy deny: block immediately, no elicitation.
    evaluator = self._policy_evaluator
    call_id = getattr(request, "tool_call_id", None)
    previous = sdk.evaluated_tool_calls.claim(call_id)
    action, reason = previous or ("", "")
    if evaluator is not None and previous is None:
        verdict = await evaluator("PHASE_TOOL_CALL", {"name": name, "arguments": args})
        action = getattr(verdict, "action", "") or ""
        reason = getattr(verdict, "reason", "") or "blocked by policy"
        sdk.evaluated_tool_calls.record(call_id, action, reason)
    if action == "POLICY_ACTION_DENY":
        return PermissionDecisionReject(feedback=f"Denied by Omnigent policy: {reason}")

    managed_approval = _invocation.get("managed_settings_enabled", False) or (
        getattr(request, "managed_approval_required", False) is True
    )
    # The server also uses ALLOW when no policy applies.
    if (
        action in {"", "POLICY_ACTION_ALLOW", "POLICY_ACTION_UNSPECIFIED"}
        and not managed_approval
        and sdk.permission_mode == "bypassPermissions"
    ):
        logger.info("copilot permission allowed (bypassPermissions): tool=%s", name)
        return PermissionDecisionApproveOnce()

    # Stage 2 — user elicitation: surface an approval card.
    handler = self._elicitation_handler
    if handler is not None:
        approved = await handler(name, args)
        if not approved:
            sdk.approval_refused = True
            return PermissionDecisionReject(feedback="Denied via Omnigent approval UI")
        return PermissionDecisionApproveOnce()

    # No human to ask: never auto-approve what managed settings require a
    # person to approve (the SDK's ``approve_all`` refuses these too).
    if managed_approval:
        return PermissionDecisionReject(feedback="Managed approval required")
    if action == "POLICY_ACTION_ASK" or sdk.permission_mode in PERMISSION_MODES:
        return PermissionDecisionReject(
            feedback="Copilot requested approval but no UI is available"
        )
    return PermissionDecisionApproveOnce()


def _translate_child(original: Callable, module: Any) -> Callable:
    @functools.wraps(original)
    def translate(self, event, ctx):
        if isinstance(event, module.SubAgentCompleted):
            from omnigent._fork.copilot_children import Child, ChildCompletion
            from omnigent.inner.copilot_executor import _finalize_usage

            if isinstance(event, Child):
                ctx.emit(
                    ChildCompletion(
                        type="subagent.completed",
                        child_key=event.child_key,
                        ok=event.ok,
                        summary=event.summary,
                        model=event.model,
                        reasoning_effort=event.reasoning_effort,
                        usage=_finalize_usage(event.counters),
                    )
                )
                return None
        return original(self, event, ctx)

    return translate


async def complete_child(client, *, completion, **kwargs) -> None:
    from omnigent.runner.acp_subagent_sessions import _complete_acp_subagent_child

    await _complete_acp_subagent_child(client, **kwargs)
    if not completion:
        return
    future = kwargs["child_id_future"]
    if not future.done() or future.cancelled() or future.exception() is not None:
        return
    import httpx

    from omnigent.util.http_retry import wait_out_rate_limits

    reports = {}
    model = completion.get("model")
    if model:
        reports["external_model_change"] = {"model": model}
    if effort := completion.get("reasoning_effort"):
        reports["external_reasoning_effort_change"] = {"reasoning_effort": effort}
    if usage := completion.get("usage"):
        counters = {
            f"cumulative_{key}": value
            for key, value in usage.items()
            if key in {"input_tokens", "output_tokens", "cache_read_input_tokens", "cost_usd"}
        }
        if counters:
            reports["external_session_usage"] = {**counters, "model": model}
    for kind, data in reports.items():
        body = {"type": kind, "data": data}
        try:
            response = await wait_out_rate_limits(
                lambda body=body: client.post(f"/v1/sessions/{future.result()}/events", json=body)
            )
            response.raise_for_status()
        except httpx.HTTPError:
            logger.warning("Failed to post %s for child %s", kind, future.result(), exc_info=True)


register(
    Patch(
        "omnigent.runtime.harnesses._executor_adapter",
        "ExecutorAdapter._translate_event",
        _translate_child,
        "96a4c9a517b4b612",
        "carry SDK child accounting on the runner-only completion frame",
    )
)


def _refuse_mode_commands(original: Callable, _module: Any) -> Callable:
    from omnigent._fork.copilot_modes import wrap_run_turn

    return wrap_run_turn(original)


register(
    Patch(
        "omnigent.inner.copilot_executor",
        "CopilotExecutor.run_turn",
        _refuse_mode_commands,
        "9e79809bafe6ee2d",
        "a turn cannot change the session's permission or execution mode",
    )
)
