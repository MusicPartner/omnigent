"""Codex SDK ``request_user_input_async`` questions become question cards.

The async tool returns to the model at once and the question travels on an
``agentMessage`` item (``delivery: "async"``), not as a server request, so the
``requestUserInput`` bridge in :mod:`omnigent.inner.codex_sdk_question` never
sees it. The turn loop hands each such item to :class:`AsyncQuestions`, which
shows the same card while the turn runs; once the model finishes, the loop
starts a follow-up turn carrying the answers in the tagged reply the Codex TUI
sends.

Usage arrives around the same moment: Codex can report a turn's last request after
the final answer, and names no model on a thread that chose none.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from omnigent.errors import HarnessTransportClosedError
from omnigent.inner.codex_sdk_policy_hook import _OWNER_ATTR
from omnigent.inner.codex_sdk_question import ask_person
from omnigent.inner.unwatched_answer import UnwatchedAnswer

if TYPE_CHECKING:
    from omnigent.harnesses.codex_native.async_question import CodexAsyncQuestion
    from omnigent.inner.codex_executor import _CodexAppServerSession

_USAGE_METHOD = "thread/tokenUsage/updated"
_FINAL_ANSWER_DRAIN_SECONDS = 0.25


def _request_params(question: CodexAsyncQuestion) -> dict[str, Any]:
    """Shape *question* as the params of a ``requestUserInput`` request."""
    return {
        "questions": [
            {
                "id": str(question.index),
                "question": question.title,
                "options": [{"label": label} for label in question.options],
            }
        ]
    }


class AsyncQuestions:
    """The async questions one Codex turn asked and their answers.

    :param owner: The executor owning the session. ``None`` leaves questions unanswered.
    """

    def __init__(self, owner: object | None) -> None:
        self._owner = owner
        self._tasks: dict[str, asyncio.Task[str | None]] = {}

    @classmethod
    def for_session(cls, session: object) -> AsyncQuestions:
        """Build the bridge for *session*'s owning executor."""
        return cls(getattr(session, _OWNER_ATTR, None))

    def observe(self, params: dict[str, Any]) -> None:
        """Start a card for each new async question in ``item/completed`` *params*."""
        # Deferred: the parsing lives in the native forwarder, whose imports
        # reach codex_executor, which imports this module.
        from omnigent.harnesses.codex_native.async_question import codex_async_questions

        for question in codex_async_questions(params):
            if question.key in self._tasks:
                continue
            self._tasks[question.key] = asyncio.get_running_loop().create_task(self._ask(question))

    async def collect(self) -> list[str]:
        """Wait for every asked question; return the tagged replies, in asking order.

        Unanswered, declined or failed questions yield no reply. Clears the
        bridge so the same question is never answered twice.
        """
        tasks, self._tasks = list(self._tasks.values()), {}
        replies = await asyncio.gather(*tasks)
        return [reply for reply in replies if reply]

    async def next_turn(self, session: _CodexAppServerSession, turn: object = None) -> str | None:
        """Send the answers to Codex as a follow-up turn of *session*'s thread.

        :param session: The app-server session whose turn is done.
        :param turn: The completed turn. An interrupted one ends now and drops the open cards.
        :returns: The new turn's id, or ``None`` when there is nothing to send.
        """
        # Deferred: codex_executor imports this module.
        from omnigent.inner.codex_executor import _codex_turn_status

        if _codex_turn_status(turn) == "interrupted":
            self.cancel()
            return None
        replies = await self.collect()
        if not replies or session.thread_id is None:
            return None
        text = {"type": "text", "text": "\n".join(replies)}
        response = await session._request(
            "turn/start", {"threadId": session.thread_id, "input": [text]}
        )
        turn_id = response.get("result", {}).get("turn", {}).get("id")
        return turn_id if isinstance(turn_id, str) and turn_id else None

    def cancel(self) -> None:
        """Drop every open question, e.g. when the turn ends another way."""
        tasks, self._tasks = list(self._tasks.values()), {}
        for task in tasks:
            task.cancel()

    async def _ask(self, question: CodexAsyncQuestion) -> str | None:
        from omnigent.harnesses.codex_native.async_question import async_question_reply_text

        result = await ask_person(self._owner, _request_params(question))
        # The model did not wait, so it needs no turn to hear that nobody could answer.
        if isinstance(result, UnwatchedAnswer):
            return None
        return async_question_reply_text(question, result)


def record_usage(
    session: _CodexAppServerSession, params: dict[str, Any], model: str | None
) -> None:
    """Keep the usage in *params* as the running turn's, under the model that ran."""
    # Deferred: codex_executor imports this module.
    from omnigent.inner import codex_executor as executor

    model = model or session._thread_model
    total_raw = executor._extract_codex_thread_total_usage(params)
    if total_raw is not None:
        session._thread_usage_total_raw = total_raw
        usage = executor._codex_turn_usage_from_totals(
            total_raw, session._thread_usage_baseline_raw, model
        )
    else:
        usage = executor._extract_codex_last_turn_usage(params, model)
    # Context occupancy reflects the latest request, not the cumulative total.
    if usage is not None:
        context_tokens = executor._extract_codex_context_tokens(params)
        if context_tokens is not None:
            usage["context_tokens"] = context_tokens
    session._last_turn_usage = usage


async def drain_after_final_answer(
    session: _CodexAppServerSession, active_turn_id: str, model: str | None
) -> None:
    """Wait a moment for the usage that Codex reports after the final answer.

    :param active_turn_id: The turn that gave the answer, e.g. ``"turn-1"``.
    :param model: Model to attribute the usage to; ``None`` takes the thread's.
    """
    clock = asyncio.get_running_loop().time
    deadline = clock() + _FINAL_ANSWER_DRAIN_SECONDS
    while (remaining := deadline - clock()) > 0:
        if session._events.empty():
            await asyncio.sleep(min(0.01, remaining))
            continue
        message = session._events.get_nowait()
        if isinstance(message, HarnessTransportClosedError):
            # A completed turn remains successful when its process exits.
            return
        session._record_event(message)
        params = message.get("params", {})
        if not isinstance(params, dict) or params.get("turnId") not in (None, "", active_turn_id):
            continue
        method = message.get("method")
        if method == _USAGE_METHOD:
            record_usage(session, params, model)
        elif (
            method == "turn/completed" and params.get("turn", {}).get("id") == active_turn_id
        ) or (method == "item/completed" and _is_final_answer(params.get("item"))):
            return


def _is_final_answer(item: object) -> bool:
    return (
        isinstance(item, dict)
        and item.get("type") == "agentMessage"
        and item.get("phase") == "final_answer"
    )
