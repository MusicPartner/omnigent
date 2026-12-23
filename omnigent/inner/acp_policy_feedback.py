"""A policy's reason, returned to an ACP agent whose unattended session rejected the call."""

from __future__ import annotations

from typing import TYPE_CHECKING

from omnigent.inner.acp_assisted import reject_once
from omnigent.inner.tool_event_wrappers import POLICY_REFUSAL

if TYPE_CHECKING:
    from omnigent.inner.acp_executor import AcpExecutor


def permission_result(
    executor: AcpExecutor, params: dict, allow: bool, option_id: str | None
) -> dict:
    refusal = POLICY_REFUSAL.get()
    POLICY_REFUSAL.set(None)
    if refusal and refusal.reason and refusal.data == {"unattended_rejection": True}:
        feedback = {"ai.omnigent/policyFeedback": refusal.reason}
        return {**reject_once(executor, params), "_meta": feedback}
    return executor._permission_outcome(params, allow=allow, option_id=option_id)
