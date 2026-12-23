"""A policy's reason, returned to an ACP agent whose unattended session rejected the call."""

from __future__ import annotations

import functools
from collections.abc import Callable
from typing import TYPE_CHECKING

from omnigent.inner.acp_assisted import reject_once
from omnigent.inner.tool_event_wrappers import POLICY_REFUSAL

if TYPE_CHECKING:
    from omnigent.inner.acp_executor import AcpExecutor


def wrap_permission_outcome(
    original: Callable[..., dict], executor_class: type[AcpExecutor]
) -> Callable[..., dict]:
    """Add the refusal the decision just recorded; without one the outcome is upstream's."""

    @functools.wraps(original)
    def permission_outcome(params: dict, *, allow: bool, option_id: str | None = None) -> dict:
        refusal = POLICY_REFUSAL.get()
        POLICY_REFUSAL.set(None)
        if refusal and refusal.reason and refusal.data == {"unattended_rejection": True}:
            feedback = {"ai.omnigent/policyFeedback": refusal.reason}
            return {**reject_once(executor_class, params), "_meta": feedback}
        return original(params, allow=allow, option_id=option_id)

    return permission_outcome
