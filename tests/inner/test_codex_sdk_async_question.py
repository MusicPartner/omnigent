"""Codex SDK ``request_user_input_async`` questions: cards and the answer turn."""

from __future__ import annotations

import asyncio
import json
from typing import Any
from unittest.mock import AsyncMock

import pytest

from omnigent.harnesses.codex_native import forwarder
from omnigent.harnesses.codex_native.async_question import (
    CodexAsyncQuestion,
    async_question_reply_text,
    codex_async_questions,
)
from omnigent.inner.codex_executor import _CodexAppServerSession
from omnigent.inner.codex_sdk_async_question import AsyncQuestions
from omnigent.inner.codex_sdk_policy_hook import _OWNER_ATTR

# Recorded shape of an async question's ``item/completed`` frame.
ASYNC_FRAME: dict[str, Any] = {
    "threadId": "thread-1",
    "turnId": "turn-1",
    "item": {
        "id": "call_abc",
        "type": "agentMessage",
        "delivery": "async",
        "text": "",
        "questions": [{"title": "Pick one", "options": ["Alpha", "Beta"]}],
    },
}


class _Owner:
    def __init__(self, outcome: Any = None, error: Exception | None = None) -> None:
        self.outcome = outcome
        self.error = error
        self.seen: list[dict[str, Any]] = []

    async def _ask_question_handler(self, tool_input: dict[str, Any]) -> Any:
        self.seen.append(tool_input)
        if self.error is not None:
            raise self.error
        return self.outcome


class _FakeProcess:
    returncode = None


def test_parsing_is_shared_with_the_native_forwarder() -> None:
    assert forwarder._codex_async_questions is codex_async_questions
    assert forwarder._CodexAsyncQuestion is CodexAsyncQuestion
    assert forwarder._async_question_reply_text is async_question_reply_text


def test_reply_text_is_the_tagged_tui_format() -> None:
    (question,) = codex_async_questions(ASYNC_FRAME)
    reply = async_question_reply_text(question, {"answers": {"0": {"answers": ["Alpha"]}}})
    assert reply is not None
    body = reply.removeprefix("<send_user_message_question_reply>\n").removesuffix(
        "\n</send_user_message_question_reply>"
    )
    (entry,) = json.loads(body)
    assert entry["answer"] == "Alpha"
    assert entry["question"] == "Pick one"
    assert json.loads(entry["questionItemId"]) == ["request_user_input_async", "call_abc", 0]


@pytest.mark.asyncio
async def test_question_becomes_a_card_and_its_answer_a_tagged_reply() -> None:
    owner = _Owner(outcome={"answers": {"Pick one": "Beta"}})
    questions = AsyncQuestions(owner)
    questions.observe(ASYNC_FRAME)
    questions.observe(ASYNC_FRAME)  # a repeated frame asks nothing twice

    (reply,) = await questions.collect()

    assert owner.seen == [
        {
            "questions": [
                {
                    "question": "Pick one",
                    "options": [{"label": "Alpha"}, {"label": "Beta"}],
                    "multiSelect": False,
                }
            ]
        }
    ]
    assert '"answer":"Beta"' in reply
    assert await questions.collect() == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "owner",
    [
        None,
        _Owner(outcome="declined"),
        _Owner(error=RuntimeError("boom")),
    ],
)
async def test_unanswered_question_yields_no_reply(owner: _Owner | None) -> None:
    questions = AsyncQuestions(owner)
    questions.observe(ASYNC_FRAME)
    assert await questions.collect() == []


@pytest.mark.asyncio
async def test_other_items_and_optionless_questions_ask_nothing() -> None:
    owner = _Owner(outcome={"answers": {}})
    questions = AsyncQuestions(owner)
    questions.observe({"threadId": "t", "item": {"id": "x", "type": "agentMessage", "text": "hi"}})
    optionless = json.loads(json.dumps(ASYNC_FRAME))
    optionless["item"]["questions"] = [{"title": "Free text?", "options": []}]
    questions.observe(optionless)
    assert await questions.collect() == []
    assert owner.seen == []


@pytest.mark.asyncio
async def test_for_session_reads_the_owner_the_policy_hook_attached() -> None:
    owner = _Owner(outcome={"answers": {"Pick one": "Alpha"}})
    session = _CodexAppServerSession(codex_path="codex", cwd=".", env={}, tool_executor=None)
    setattr(session, _OWNER_ATTR, owner)
    questions = AsyncQuestions.for_session(session)
    questions.observe(ASYNC_FRAME)
    assert len(await questions.collect()) == 1


def _session(owner: _Owner, request: AsyncMock) -> _CodexAppServerSession:
    session = _CodexAppServerSession(codex_path="codex", cwd=".", env={}, tool_executor=None)
    session.start = AsyncMock()
    session._proc = _FakeProcess()
    session.thread_id = "thread-1"
    session._request = request
    setattr(session, _OWNER_ATTR, owner)
    return session


async def _run_turn(session: _CodexAppServerSession) -> list[Any]:
    return [
        event
        async for event in session.run_turn(
            messages=[{"role": "user", "content": "ask me"}],
            tools=[],
            system_prompt="",
            model="test-model",
            cwd=".",
            sandbox="workspace-write",
        )
    ]


def _final_answer(turn_id: str, text: str) -> dict[str, Any]:
    return {
        "method": "item/completed",
        "params": {
            "turnId": turn_id,
            "item": {
                "id": f"msg-{turn_id}",
                "type": "agentMessage",
                "phase": "final_answer",
                "text": text,
            },
        },
    }


@pytest.mark.asyncio
async def test_turn_sends_the_answer_as_a_follow_up_turn() -> None:
    owner = _Owner(outcome={"answers": {"Pick one": "Beta"}})
    request = AsyncMock(
        side_effect=[
            {"result": {"turn": {"id": "turn-1"}}},
            {"result": {"turn": {"id": "turn-2"}}},
        ]
    )
    session = _session(owner, request)
    for message in (
        {"method": "item/completed", "params": ASYNC_FRAME},
        _final_answer("turn-1", "asked"),
        # A late event of the first turn is ignored once the answer turn runs.
        {"method": "turn/completed", "params": {"turn": {"id": "turn-1"}}},
        _final_answer("turn-2", "thanks, Beta"),
    ):
        session._events.put_nowait(message)

    events = await _run_turn(session)

    assert events[-1].response == "thanks, Beta"
    method, params = request.await_args_list[1].args[:2]
    assert method == "turn/start"
    assert params["threadId"] == "thread-1"
    assert params["input"][0]["text"].startswith("<send_user_message_question_reply>")
    assert '"answer":"Beta"' in params["input"][0]["text"]
    assert session.active_turn_id is None


@pytest.mark.asyncio
async def test_turn_without_a_reply_completes_normally() -> None:
    owner = _Owner(outcome="declined")
    request = AsyncMock(return_value={"result": {"turn": {"id": "turn-1"}}})
    session = _session(owner, request)
    for message in (
        {"method": "item/completed", "params": ASYNC_FRAME},
        _final_answer("turn-1", "asked"),
    ):
        session._events.put_nowait(message)

    events = await _run_turn(session)

    assert events[-1].response == "asked"
    assert request.await_count == 1


@pytest.mark.asyncio
async def test_a_completed_turn_sends_the_answer_and_drops_its_own_text() -> None:
    owner = _Owner(outcome={"answers": {"Pick one": "Beta"}})
    request = AsyncMock(
        side_effect=[
            {"result": {"turn": {"id": "turn-1"}}},
            {"result": {"turn": {"id": "turn-2"}}},
        ]
    )
    session = _session(owner, request)
    delta = {"turnId": "turn-1", "itemId": "msg-1", "delta": "asked"}
    for message in (
        {"method": "item/agentMessage/delta", "params": delta},
        {"method": "item/completed", "params": ASYNC_FRAME},
        {"method": "turn/completed", "params": {"turn": {"id": "turn-1", "status": "completed"}}},
        {
            "method": "turn/completed",
            "params": {"turn": {"id": "turn-2", "status": "interrupted"}},
        },
    ):
        session._events.put_nowait(message)

    events = await _run_turn(session)

    assert request.await_count == 2
    # The answer turn said nothing; the first turn's text is not its response.
    assert events[-1].response == ""
    assert session.active_turn_id is None


class _UnansweredOwner:
    async def _ask_question_handler(self, tool_input: dict[str, Any]) -> Any:
        await asyncio.Event().wait()


@pytest.mark.asyncio
async def test_interrupted_turn_ends_without_waiting_for_open_questions() -> None:
    request = AsyncMock(return_value={"result": {"turn": {"id": "turn-1"}}})
    session = _session(_UnansweredOwner(), request)  # type: ignore[arg-type]
    for message in (
        {"method": "item/completed", "params": ASYNC_FRAME},
        {
            "method": "turn/completed",
            "params": {"turn": {"id": "turn-1", "status": "interrupted"}},
        },
    ):
        session._events.put_nowait(message)

    events = await asyncio.wait_for(_run_turn(session), timeout=10)

    assert type(events[-1]).__name__ == "TurnComplete"
    assert request.await_count == 1
