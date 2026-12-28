"""Accepting a pending question needs an answer."""

from __future__ import annotations

from typing import Any

from omnigent.errors import ErrorCode, OmnigentError


def unanswered_questions(params: Any, action: str, content: Any) -> list[str]:
    """List the questions of an ``accept`` verdict that carries no answers at all.

    An ``accept`` without any answer content clears the card but leaves the agent
    waiting for input that never comes, so the resolve route rejects it. Any
    non-empty content passes: harnesses answer in their own shapes (free text,
    multi-select lists, option ids), so per-question validation is theirs.

    :param params: Stored elicitation params, e.g.
        ``{"ask_user_question": {"questions": [{"question": "Which fix?",
        "multiSelect": False, "options": [...]}]}}``.
    :param action: The verdict's action: ``"accept"``, ``"decline"`` or ``"cancel"``.
    :param content: The verdict's ``content``, e.g. ``{"Which fix?": "A"}``.
    :returns: Every question text when the accept has no answer content; empty
        otherwise, for a decline or cancel, and for an elicitation with no question form.
    """
    ask = params.get("ask_user_question") if isinstance(params, dict) else None
    questions = ask.get("questions") if isinstance(ask, dict) else None
    if action != "accept" or not isinstance(questions, list) or content:
        return []
    return [
        entry["question"]
        for entry in questions
        if isinstance(entry, dict) and isinstance(entry.get("question"), str)
    ]


def require_answers(pending: tuple[Any, dict[str, Any]] | None, action: str, content: Any) -> None:
    """Refuse an ``accept`` of the pending elicitation that has no answer content.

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
