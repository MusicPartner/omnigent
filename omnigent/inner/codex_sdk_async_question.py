"""Codex SDK ``request_user_input_async`` questions become question cards.

The async tool returns to the model at once and the question travels on an
``agentMessage`` item (``delivery: "async"``), not as a server request, so the
``requestUserInput`` bridge in :mod:`omnigent.inner.codex_sdk_question` never
sees it. The turn loop hands each such item to :class:`AsyncQuestions`, which
shows the same card while the turn runs; once the model finishes, the loop
starts a follow-up turn carrying the answers in the tagged reply the Codex TUI
sends.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from omnigent.inner.codex_sdk_policy_hook import _OWNER_ATTR
from omnigent.inner.codex_sdk_question import ask_person
from omnigent.inner.unwatched_answer import UnwatchedAnswer

if TYPE_CHECKING:
    from omnigent.harnesses.codex_native.async_question import CodexAsyncQuestion
    from omnigent.inner.codex_executor import _CodexAppServerSession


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
