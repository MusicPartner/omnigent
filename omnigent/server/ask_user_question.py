"""Structured extraction of Claude's AskUserQuestion tool input.

Shared by the server permission/elicitation routes and the claude-sdk
elicitation bridge (``runtime/harnesses/_executor_adapter.py``). Both ship
the returned structure to the UI as the ``ask_user_question`` extra on
``ElicitationRequestParams`` so the front-end renders an interactive option
form instead of the truncated ``content_preview`` blob.

Kept dependency-free (stdlib/typing only) so runtime code can import it
without pulling in server-route modules.
"""

from __future__ import annotations

from typing import Any


def structured_ask_user_question(tool_input: Any) -> dict[str, Any] | None:
    """Build a structured AskUserQuestion payload for elicitation extras.

    The returned shape is the same one the UI's
    :file:`web/src/lib/askUserQuestion.ts` consumes, so the front-end can
    render an interactive option form directly.

    :param tool_input: The ``tool_input`` field from the tool call.
    :returns: ``{"questions": [...]}`` on success, or ``None`` when the
        input doesn't carry a usable AskUserQuestion shape (no questions,
        malformed options, etc.) — caller falls back to the binary
        preview-only render.
    """
    if not isinstance(tool_input, dict):
        return None
    questions_raw = tool_input.get("questions")
    if not isinstance(questions_raw, list) or not questions_raw:
        return None
    questions: list[dict[str, Any]] = []
    for entry in questions_raw:
        if not isinstance(entry, dict):
            continue
        question_text = entry.get("question")
        if not isinstance(question_text, str) or not question_text:
            continue
        options_raw = entry.get("options")
        if not isinstance(options_raw, list):
            continue
        options: list[dict[str, Any]] = []
        for opt in options_raw:
            if isinstance(opt, dict):
                label = opt.get("label")
                if not isinstance(label, str) or not label:
                    continue
                option: dict[str, Any] = {"label": label}
                description = opt.get("description")
                if isinstance(description, str) and description:
                    option["description"] = description
                # Optional per-option preview snippet; pass through verbatim for the UI.
                preview = opt.get("preview")
                if isinstance(preview, str) and preview:
                    option["preview"] = preview
                options.append(option)
            elif isinstance(opt, str) and opt:
                options.append({"label": opt})
        if not options:
            continue
        question: dict[str, Any] = {
            "question": question_text,
            "options": options,
            "multiSelect": entry.get("multiSelect") is True,
        }
        header = entry.get("header")
        if isinstance(header, str) and header:
            question["header"] = header
        questions.append(question)
    if not questions:
        return None
    return {"questions": questions}


def unanswered_questions(params: Any, action: str, content: Any) -> list[str]:
    """List the questions an ``accept`` verdict leaves unanswered.

    An ``accept`` without answers clears the card but leaves Claude waiting for
    input that never comes, so the resolve route rejects it.

    :param params: Stored elicitation params, e.g.
        ``{"ask_user_question": {"questions": [{"question": "Which fix?",
        "multiSelect": False, "options": [...]}]}}``.
    :param action: The verdict's action: ``"accept"``, ``"decline"`` or ``"cancel"``.
    :param content: The verdict's ``content``, keyed by question text, e.g.
        ``{"Which fix?": "A"}``. A multi-select answer may be a list of labels.
    :returns: Question texts without a non-empty string answer. Empty for a
        decline or cancel, and for an elicitation with no question form.
    """
    ask = params.get("ask_user_question") if isinstance(params, dict) else None
    questions = ask.get("questions") if isinstance(ask, dict) else None
    if action != "accept" or not isinstance(questions, list):
        return []
    answers = content if isinstance(content, dict) else {}
    missing: list[str] = []
    for entry in questions:
        if not isinstance(entry, dict) or not isinstance(entry.get("question"), str):
            continue
        text = entry["question"]
        answer = answers.get(text)
        if isinstance(answer, str) and answer.strip():
            continue
        labels = answer if entry.get("multiSelect") is True and isinstance(answer, list) else []
        if labels and all(isinstance(label, str) for label in labels):
            continue
        missing.append(text)
    return missing
