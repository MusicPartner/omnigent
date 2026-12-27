"""The reason returned to an ACP agent whose unattended session rejected the call."""

from __future__ import annotations

import contextvars
import functools
from collections.abc import Callable
from typing import TYPE_CHECKING

from omnigent.inner.acp_assisted import reject_once
from omnigent.inner.tool_event_wrappers import POLICY_REFUSAL

if TYPE_CHECKING:
    from omnigent.inner.acp_executor import AcpExecutor
    from omnigent.server.schemas import ElicitationResult

# The reason an unwatched session refused the card this task asked for.
_UNANSWERED: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "acp_unattended_answer", default=None
)


def note_elicitation_answer(result: ElicitationResult) -> None:
    """Record why the server answered this task's card itself, or that a person did."""
    reason = (result.content or {}).get("unattended_rejection")
    _UNANSWERED.set(reason if result.action == "cancel" and isinstance(reason, str) else None)


def wrap_permission_outcome(
    original: Callable[..., dict], executor_class: type[AcpExecutor]
) -> Callable[..., dict]:
    """Add the refusal the decision just recorded; without one the outcome is upstream's."""

    @functools.wraps(original)
    def permission_outcome(params: dict, *, allow: bool, option_id: str | None = None) -> dict:
        refusal, unanswered = POLICY_REFUSAL.get(), _UNANSWERED.get()
        POLICY_REFUSAL.set(None)
        _UNANSWERED.set(None)
        reason = None if allow else unanswered
        if refusal and refusal.reason and refusal.data == {"unattended_rejection": True}:
            reason = refusal.reason
        if reason:
            feedback = {"ai.omnigent/policyFeedback": reason}
            return {**reject_once(executor_class, params), "_meta": feedback}
        return original(params, allow=allow, option_id=option_id)

    return permission_outcome
