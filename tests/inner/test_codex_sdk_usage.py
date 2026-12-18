"""Codex can finish the assistant message before reporting the request's usage."""

import asyncio
from unittest.mock import AsyncMock

import pytest

from tests.inner.test_codex_sdk_async_question import _final_answer, _Owner, _run_turn, _session


@pytest.mark.asyncio
@pytest.mark.parametrize("counter, delay", [("last", 0), ("total", 0), ("last", 0.02)])
async def test_final_answer_includes_trailing_usage(counter: str, delay: float) -> None:
    turn = {"id": "turn-1"}
    session = _session(_Owner(), AsyncMock(return_value={"result": {"turn": turn}}))
    session._events.put_nowait(_final_answer("turn-1", "done"))
    next_event = {"method": "account/rateLimits/updated", "params": {}}

    def enqueue_tail() -> None:
        session._events.put_nowait(
            {
                "method": "thread/tokenUsage/updated",
                "params": {
                    "turnId": "turn-1",
                    "tokenUsage": {counter: {"inputTokens": 7, "outputTokens": 3}},
                },
            }
        )
        session._events.put_nowait({"method": "turn/completed", "params": {"turn": turn}})
        session._events.put_nowait(next_event)

    if delay:
        timer = asyncio.get_running_loop().call_later(delay, enqueue_tail)
        try:
            complete = (await _run_turn(session))[-1]
        finally:
            timer.cancel()
    else:
        enqueue_tail()
        complete = (await _run_turn(session))[-1]

    assert session._events.get_nowait() is next_event
    assert complete.response == "done"
    assert complete.usage["model"] == "test-model"
    assert complete.usage["input_tokens"] == 7
    assert complete.usage["output_tokens"] == 3
