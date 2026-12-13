"""Accepting a pending question needs an answer for every question it asks."""

from __future__ import annotations

from typing import Any

from omnigent.errors import ErrorCode, OmnigentError
from omnigent.server.ask_user_question import unanswered_questions


def require_answers(pending: tuple[Any, dict[str, Any]] | None, action: str, content: Any) -> None:
    """Refuse an ``accept`` that leaves a question of the pending elicitation unanswered.

    :param pending: The pending elicitation as ``pending_elicitations.lookup`` returns
        it, or ``None`` when it is not pending here.
    :param action: The verdict, e.g. ``"accept"``.
    :param content: The verdict's content, e.g. ``{"Which branch?": "main"}``.
    :raises OmnigentError: ``INVALID_INPUT`` naming the unanswered questions.
    """
    unanswered = unanswered_questions(
        pending[1].get("params") if pending is not None else None, action, content
    )
    if unanswered:
        raise OmnigentError(
            "Accepting a question needs an answer; got none for: "
            + ", ".join(repr(text) for text in unanswered)
            + ". Send content like {'<question>': '<option label>'}, or decline.",
            code=ErrorCode.INVALID_INPUT,
        )
