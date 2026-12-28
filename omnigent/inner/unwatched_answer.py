"""What an agent without a terminal hears when the server answers its question itself.

The server answers the question of an unwatched session with "no" and says why. In the harness
process :mod:`omnigent._fork.unattended` notes that reason for each card, and the bridge that all
these harnesses ask through returns it in place of "the user dismissed the question".
"""

from __future__ import annotations

import contextvars
import functools
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from omnigent.server.schemas import ElicitationResult

    AskQuestion = Callable[[Any, dict[str, Any]], Awaitable[dict[str, Any] | str]]  # type: ignore[explicit-any]


class UnwatchedAnswer(str):
    """The server's reason; a harness that can only return answers returns it as one."""

    __slots__ = ()


# The reason an unwatched session refused the card this task asked for.
UNANSWERED: contextvars.ContextVar[UnwatchedAnswer | None] = contextvars.ContextVar(
    "unattended_answer", default=None
)


def unwatched_answer(result: ElicitationResult) -> UnwatchedAnswer | None:
    """Why the server gave *result* itself, or ``None`` when a person did."""
    reason = (result.content or {}).get("unattended_rejection")
    if result.action != "cancel" or not isinstance(reason, str) or not reason:
        return None
    return UnwatchedAnswer(reason)


def wrap_ask_question(original: AskQuestion) -> AskQuestion:
    """Return the reason that the question's card just left, else the original answer."""

    @functools.wraps(original)
    async def ask_question(self: Any, tool_input: dict[str, Any]) -> dict[str, Any] | str:
        UNANSWERED.set(None)
        outcome = await original(self, tool_input)
        reason = UNANSWERED.get()
        UNANSWERED.set(None)  # Not for the next permission request of this task.
        return reason if reason and isinstance(outcome, str) else outcome

    return ask_question
