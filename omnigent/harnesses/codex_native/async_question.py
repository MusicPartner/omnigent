"""Codex ``request_user_input_async`` questions: parsing and reply format.

Default-mode async questions ride on an ``agentMessage`` item
(``delivery: "async"``); the Codex TUI answers them with a tagged user message.
Shared by the native forwarder and the Codex SDK executor.
"""

from __future__ import annotations

import json
from dataclasses import dataclass

from omnigent.util.json_types import JsonObject as _JsonObject

CODEX_ASYNC_QUESTION_TOOL = "request_user_input_async"
CODEX_ASYNC_QUESTION_REQUEST_PREFIX = "async_question:"
CODEX_ASYNC_QUESTION_REPLY_TAG = "send_user_message_question_reply"


@dataclass(frozen=True)
class CodexAsyncQuestion:
    """
    One question from a Codex ``request_user_input_async`` call.

    The Codex TUI answers each question of a call on its own, so each gets
    its own card.

    :param item_id: Codex ``agentMessage`` item id, e.g. ``"call_abc"``.
    :param index: Position of the question in the call, e.g. ``0``. Codex
        identifies an answer by item id and index.
    :param title: Question text, e.g. ``"Pick one"``.
    :param options: Option labels, e.g. ``("Alpha", "Beta")``.
    :param thread_id: Asking Codex thread id, e.g. ``"thread_abc"``.
    :param turn_id: Asking Codex turn id, e.g. ``"turn_abc"``, or ``None``.
    """

    item_id: str
    index: int
    title: str
    options: tuple[str, ...]
    thread_id: str
    turn_id: str | None

    @property
    def key(self) -> str:
        """
        Identify the question within the session.

        :returns: Key, e.g. ``"call_abc:0"``.
        """
        return async_question_key(self.item_id, self.index)

    @property
    def request_id(self) -> str:
        """
        Synthetic ``requestUserInput`` request id for the question card.

        :returns: Request id, e.g. ``"async_question:call_abc:0"``.
        """
        return f"{CODEX_ASYNC_QUESTION_REQUEST_PREFIX}{self.key}"


def async_question_key(item_id: str, index: int) -> str:
    """
    Build the key of one async question.

    :param item_id: Codex ``agentMessage`` item id, e.g. ``"call_abc"``.
    :param index: Position of the question in the call, e.g. ``0``.
    :returns: Key, e.g. ``"call_abc:0"``.
    """
    return f"{item_id}:{index}"


def codex_async_questions(params: _JsonObject) -> list[CodexAsyncQuestion]:
    """
    Parse the questions of a Codex async question from ``item/completed`` params.

    :param params: Codex ``item/completed`` params whose ``agentMessage``
        item carries ``delivery: "async"`` and ``questions``, e.g.
        ``[{"title": "Pick one", "options": ["Alpha", "Beta"]}]``.
    :returns: Parsed questions in asking order; empty for any other item.
    """
    item = params.get("item")
    if not isinstance(item, dict) or item.get("type") != "agentMessage":
        return []
    item_id = item.get("id")
    thread_id = params.get("threadId")
    turn_id = params.get("turnId")
    raw_questions = item.get("questions")
    if item.get("delivery") != "async" or not isinstance(raw_questions, list):
        return []
    if not isinstance(item_id, str) or not item_id:
        return []
    if not isinstance(thread_id, str) or not thread_id:
        return []
    questions: list[CodexAsyncQuestion] = []
    for index, raw_question in enumerate(raw_questions):
        if not isinstance(raw_question, dict):
            continue
        title = raw_question.get("title")
        options = raw_question.get("options")
        if not isinstance(title, str) or not title:
            continue
        labels = tuple(
            option
            for option in (options if isinstance(options, list) else [])
            if isinstance(option, str) and option
        )
        questions.append(
            CodexAsyncQuestion(
                item_id=item_id,
                index=index,
                title=title,
                options=labels,
                thread_id=thread_id,
                turn_id=turn_id if isinstance(turn_id, str) and turn_id else None,
            )
        )
    return questions


def async_question_reply_text(
    question: CodexAsyncQuestion,
    result: _JsonObject | None,
) -> str | None:
    """
    Format Omnigent answers as the Codex TUI's async question reply message.

    :param question: Parsed Codex async question.
    :param result: Codex ``requestUserInput`` result, e.g.
        ``{"answers": {"0": {"answers": ["Alpha"]}}}``.
    :returns: Tagged user message text with one entry, as the TUI sends for
        each answered question, or ``None`` when nothing was answered.
    """
    answers = result.get("answers") if result is not None else None
    answer = answers.get(str(question.index)) if isinstance(answers, dict) else None
    values = answer.get("answers") if isinstance(answer, dict) else None
    texts = [
        value
        for value in (values if isinstance(values, list) else [])
        if isinstance(value, str) and value
    ]
    if not texts:
        return None
    question_item_id = [CODEX_ASYNC_QUESTION_TOOL, question.item_id, question.index]
    entry = {
        "answer": ", ".join(texts),
        "question": question.title,
        "questionItemId": json.dumps(question_item_id, separators=(",", ":")),
    }
    body = json.dumps([entry], ensure_ascii=False, separators=(",", ":"))
    tag = CODEX_ASYNC_QUESTION_REPLY_TAG
    return f"<{tag}>\n{body}\n</{tag}>"
