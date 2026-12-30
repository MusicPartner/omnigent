"""Answer the Codex SDK app-server's own requests so a turn never waits on them.

``item/tool/requestUserInput`` becomes the card that a Codex terminal shows for
it; any other server request gets a JSON-RPC error. Not Windows-specific:
:mod:`omnigent._fork.codex_sdk_question` wraps the session's frame reader.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import logging
import secrets
from collections.abc import Callable
from typing import Any

from omnigent.inner.codex_sdk_policy_hook import _OWNER_ATTR
from omnigent.inner.unwatched_answer import UnwatchedAnswer, unwatched_answer

logger = logging.getLogger(__name__)

REQUEST_USER_INPUT = "item/tool/requestUserInput"
# Server requests the turn loop already answers itself.
_HANDLED_ELSEWHERE = frozenset({"item/tool/call"})
_METHOD_NOT_FOUND = -32601
_TASKS_ATTR = "_omnigent_question_tasks"


async def ask_person(owner: object, params: dict[str, Any]) -> dict[str, Any] | UnwatchedAnswer:
    """Show the questions in *params* on the card that a Codex terminal uses.

    :param owner: The executor; its ``_form_elicitation_handler`` shows the card.
    :param params: The params of a ``requestUserInput`` request.
    :returns: Codex's ``ToolRequestUserInputResponse``, without answers when there are none, or
        why nobody could answer.
    """
    from omnigent.server.routes._codex_elicitation import parse_codex_elicitation_request

    handler = getattr(owner, "_form_elicitation_handler", None)
    if handler is None:
        return {"answers": {}}
    card_id = f"elicit_{secrets.token_hex(16)}"
    try:
        request = parse_codex_elicitation_request(
            {"id": card_id, "method": REQUEST_USER_INPUT, "params": params}
        )
        result = await handler(card_id, request.params)
        return unwatched_answer(result) or request.build_response(result)
    except Exception:
        logger.exception("Codex question failed; answering empty")
        return {"answers": {}}


async def answer_user_input(session: Any, message: dict[str, Any]) -> None:
    """Reply to one ``item/tool/requestUserInput`` request, always, so Codex never waits."""
    params = message.get("params") or {}
    result = await ask_person(getattr(session, _OWNER_ATTR, None), params)
    if isinstance(result, UnwatchedAnswer):
        # Codex takes nothing but answers, so the model reads the reason as one.
        told = {"answers": [str(result)]}
        ids = [entry.get("id") for entry in params["questions"] if isinstance(entry, dict)]
        result = {"answers": {key: told for key in ids if isinstance(key, str)}}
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
    if getattr(session, "elicitation_handler", None) is not None:
        from omnigent.server.routes._codex_elicitation import CODEX_ELICITATION_METHODS

        # Upstream's turn loop shows these itself, for an executor such as Databricks Genie's.
        if method in CODEX_ELICITATION_METHODS:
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
