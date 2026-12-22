"""The policy gate of a Copilot CLI (ACP) session, and the answers an unattended one gets.

Part 1 is the gate: the CLI's hook sends every tool call to it before Copilot's own review.
Which sessions need it is decided by :mod:`omnigent.inner.copilot_cli_modes`. Part 2 returns
a policy's reason to an ACP agent whose session nobody watches.
"""

from __future__ import annotations

import asyncio
import contextvars
import functools
import sys
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from omnigent.inner.acp_copilot_policy_hook import GATE_REVIEW_SECONDS, release_executor_lease
from omnigent.inner.codex_sdk_policy_hook import CodexPolicyGate

if TYPE_CHECKING:
    from omnigent.inner.acp_executor import AcpExecutor
    from omnigent.runtime.harnesses._scaffold import PolicyVerdictPayload

# --- 1. The policy gate ---


class AssistedGate(CodexPolicyGate):
    """Reuse the authenticated loopback transport, not Codex's hook dialect."""

    def environment(self) -> dict[str, str]:
        return {
            "OMNIGENT_ACP_GATE_PORT": str(self.port),
            "OMNIGENT_ACP_GATE_TOKEN": self._token,
            "OMNIGENT_ACP_PYTHON": sys.executable,
        }

    async def decide(self, payload: object) -> dict[str, object] | None:
        """Decide one tool call; policy evaluation and the card must end before the CLI's hook."""
        try:
            async with asyncio.timeout(GATE_REVIEW_SECONDS):
                return await self._decide(payload)
        except TimeoutError:
            return {
                "permissionDecision": "deny",
                "permissionDecisionReason": "The approval was not answered in time",
            }

    async def _decide(self, payload: object) -> dict[str, object] | None:
        from omnigent.inner.copilot_tool_hook import hook_policy_input

        denied: dict[str, object] = {
            "permissionDecision": "deny",
            "permissionDecisionReason": "Copilot policy check failed",
        }
        if not isinstance(payload, dict) or not payload.get("toolName"):
            return denied
        name, arguments = hook_policy_input(payload["toolName"], payload.get("toolArgs"))
        try:
            evaluator = getattr(self._owner, "_policy_evaluator", None)
            if evaluator is None:
                return denied
            verdict = await evaluator("PHASE_TOOL_CALL", {"name": name, "arguments": arguments})
        except Exception:  # noqa: BLE001
            return denied
        action = getattr(verdict, "action", None)
        if action == "POLICY_ACTION_ASK":
            # A person decides when one is attached; with no reviewer the ask is denied.
            if await _review(getattr(self._owner, "_elicitation_handler", None), name, arguments):
                return None
        if action in ("POLICY_ACTION_ALLOW", "POLICY_ACTION_UNSPECIFIED"):
            # An explicit hook allow would bypass the CLI's own safety judge.
            return None
        return {
            **denied,
            "permissionDecisionReason": getattr(verdict, "reason", "")
            or "Denied by Omnigent policy",
        }


async def _review(reviewer: Any, name: str, arguments: dict) -> bool:
    """Whether the card was approved; no reviewer or an error is a refusal."""
    if reviewer is None:
        return False
    try:
        return bool(await reviewer(name, arguments))
    except Exception:  # noqa: BLE001 - a card that cannot be shown approves nothing
        return False


async def start_behind_gate(executor: Any, start: Callable[[Any], Awaitable[None]]) -> None:
    """Start the agent with a new gate, which closes again when the start fails."""
    if gate := getattr(executor, "_copilot_gate", None):
        gate.close()
    executor._copilot_gate = AssistedGate(executor)
    await executor._copilot_gate.start()
    try:
        await start(executor)
    except BaseException:
        executor._copilot_gate.close()
        raise


def wrap_close(original: Callable) -> Callable:
    @functools.wraps(original)
    async def close(self: Any) -> None:
        try:
            await original(self)
        finally:
            release_executor_lease(self)
            if gate := getattr(self, "_copilot_gate", None):
                gate.close()

    return close


def reject_once(executor: AcpExecutor, params: dict) -> dict:
    options = [
        o
        for o in params.get("options") or []
        if isinstance(o, dict) and o.get("kind") == "reject_once" and o.get("optionId")
    ]
    return executor._permission_outcome({"options": options}, allow=False)


async def reject_residual(executor: AcpExecutor, request: dict) -> None:
    """Answer a request the CLI's judge deferred to a human; never turn it into an approval."""
    result = reject_once(executor, request.get("params") or {})
    await executor._send({"jsonrpc": "2.0", "id": request["id"], "result": result})


# --- 2. Unattended sessions ---

# The policy feedback of the permission request being decided in this task.
_FEEDBACK: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "copilot_policy_feedback", default=None
)


def permission_action(_params: dict, verdict: PolicyVerdictPayload) -> str | None:
    action = getattr(verdict, "action", None)
    rejected = action == "POLICY_ACTION_DENY" and getattr(verdict, "data", None) == {
        "unattended_rejection": True
    }
    _FEEDBACK.set(verdict.reason if rejected else None)
    return action


def permission_result(
    executor: AcpExecutor, params: dict, allow: bool, option_id: str | None
) -> dict:
    feedback = _FEEDBACK.get()
    _FEEDBACK.set(None)
    if feedback:
        return {**reject_once(executor, params), "_meta": {"ai.omnigent/policyFeedback": feedback}}
    return executor._permission_outcome(params, allow=allow, option_id=option_id)
