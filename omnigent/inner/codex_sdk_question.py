"""Answer the Codex SDK app-server's own requests so a turn never waits on them.

``item/tool/requestUserInput`` becomes an ``ask_user_question`` elicitation
through the executor's ``_ask_question_handler`` (the bridge the Copilot SDK
uses); any other server request gets a JSON-RPC error. Not Windows-specific:
:mod:`omnigent._fork.codex_sdk_question` wraps the session's frame reader.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import logging
from collections.abc import Callable
from typing import Any

from omnigent.inner.codex_sdk_policy_hook import _OWNER_ATTR
from omnigent.inner.unwatched_answer import UnwatchedAnswer

logger = logging.getLogger(__name__)

REQUEST_USER_INPUT = "item/tool/requestUserInput"
# Server requests the turn loop already answers itself.
_HANDLED_ELSEWHERE = frozenset({"item/tool/call"})
_METHOD_NOT_FOUND = -32601
_TASKS_ATTR = "_omnigent_question_tasks"


def build_question_input(params: dict[str, Any]) -> dict[str, Any]:
    """Turn Codex ``requestUserInput`` params into an ``AskUserQuestion`` tool input.

    Only questions with selectable options are kept; ``id`` stays so the answer
    can be keyed back. Empty ``questions`` means nothing can be shown.

    :param params: e.g. ``{"questions": [{"id": "fw", "question": "Pick",
        "options": [{"label": "React"}]}]}``.
    """
    questions: list[dict[str, Any]] = []
    for entry in params.get("questions") or []:
        if not isinstance(entry, dict):
            continue
        text = entry.get("question")
        options = [
            opt
            for opt in entry.get("options") or []
            if isinstance(opt, dict) and isinstance(opt.get("label"), str) and opt["label"]
        ]
        if not isinstance(entry.get("id"), str) or not isinstance(text, str):
            continue
        if not text or not options:
            continue
        question: dict[str, Any] = {"question": text, "options": options, "multiSelect": False}
        if isinstance(entry.get("header"), str) and entry["header"]:
            question["header"] = entry["header"]
        questions.append(question)
    return {"questions": questions}


def build_user_input_result(params: dict[str, Any], outcome: object) -> dict[str, Any]:
    """Shape the handler *outcome* as Codex's ``ToolRequestUserInputResponse``.

    :param params: The original request params (question ids and texts).
    :param outcome: The ask handler's return: a dict carrying ``answers``
        (question text -> label or labels) on accept, a string reason otherwise.
    :returns: ``{"answers": {question_id: {"answers": [label, ...]}}}``; empty
        ``answers`` for a decline, a dismissal or an unusable outcome.
    """
    answers: dict[str, dict[str, list[str]]] = {}
    given = outcome.get("answers") if isinstance(outcome, dict) else None
    if isinstance(given, dict):
        for entry in params.get("questions") or []:
            if not isinstance(entry, dict) or not isinstance(entry.get("id"), str):
                continue
            value = given.get(entry.get("question"), given.get(entry["id"]))
            labels = [value] if isinstance(value, str) else value
            if isinstance(labels, list):
                labels = [label for label in labels if isinstance(label, str) and label]
                if labels:
                    answers[entry["id"]] = {"answers": labels}
    return {"answers": answers}


async def answer_user_input(session: Any, message: dict[str, Any]) -> None:
    """Reply to one ``item/tool/requestUserInput`` request, always.

    Any failure still sends an empty answer so Codex never waits.
    """
    params = message.get("params")
    params = params if isinstance(params, dict) else {}
    result: dict[str, Any] = {"answers": {}}
    owner = getattr(session, _OWNER_ATTR, None)
    handler = getattr(owner, "_ask_question_handler", None)
    tool_input = build_question_input(params)
    if handler is not None and tool_input["questions"]:
        try:
            outcome = await handler(tool_input)
            if isinstance(outcome, UnwatchedAnswer):
                # Codex takes nothing but answers, so the model reads the reason as one.
                ids = [entry.get("id") for entry in params["questions"] if isinstance(entry, dict)]
                outcome = {"answers": {key: str(outcome) for key in ids if isinstance(key, str)}}
            result = build_user_input_result(params, outcome)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Codex requestUserInput bridge failed; answering empty")
    await _reply(session, {"id": message["id"], "result": result})


async def reject_request(session: Any, message: dict[str, Any]) -> None:
    """Answer a server request nobody handles with a method-not-found error."""
    error = {"code": _METHOD_NOT_FOUND, "message": f"Unsupported request: {message.get('method')}"}
    await _reply(session, {"id": message["id"], "error": error})


async def _reply(session: Any, frame: dict[str, Any]) -> None:
    try:
        await session._send_message(frame)
    except Exception as exc:  # noqa: BLE001 - the transport may already be gone
        logger.debug("Codex reply to request %s failed: %s", frame.get("id"), exc)


def dispatch_server_request(session: Any, message: dict[str, Any]) -> None:
    """Start the reply to *message* when it is a server request nobody else answers."""
    method = message.get("method")
    if not isinstance(method, str) or message.get("id") is None or method in _HANDLED_ELSEWHERE:
        return
    coro = (
        answer_user_input(session, message)
        if method == REQUEST_USER_INPUT
        else reject_request(session, message)
    )
    try:
        task = asyncio.get_running_loop().create_task(coro)
    except RuntimeError:  # no running loop: nothing to reply on
        coro.close()
        return
    tasks: set[asyncio.Task[None]] = getattr(session, _TASKS_ATTR, None) or set()
    with contextlib.suppress(AttributeError):
        setattr(session, _TASKS_ATTR, tasks)
    tasks.add(task)
    task.add_done_callback(tasks.discard)


def wrap_note_native_activity(original: Callable[..., Any]) -> Callable[..., Any]:
    """Reply to the app-server's requests as the reader sees them."""

    @functools.wraps(original)
    def _note_native_activity(self: Any, message: Any) -> None:
        original(self, message)
        if isinstance(message, dict):
            dispatch_server_request(self, message)

    return _note_native_activity
