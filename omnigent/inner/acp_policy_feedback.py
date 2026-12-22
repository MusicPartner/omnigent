"""A policy's reason, returned to an ACP agent whose unattended session rejected the call."""

from __future__ import annotations

import contextvars
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from omnigent.inner.acp_executor import AcpExecutor
    from omnigent.runtime.harnesses._scaffold import PolicyVerdictPayload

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
        from omnigent.inner.acp_assisted import reject_once

        return {**reject_once(executor, params), "_meta": {"ai.omnigent/policyFeedback": feedback}}
    return executor._permission_outcome(params, allow=allow, option_id=option_id)
