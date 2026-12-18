"""Codex can finish the assistant message before reporting the request's usage."""

from unittest.mock import AsyncMock

import pytest

from tests.inner.test_codex_sdk_async_question import _final_answer, _Owner, _run_turn, _session


@pytest.mark.asyncio
@pytest.mark.parametrize("counter", ["last", "total"])
async def test_final_answer_includes_trailing_usage(counter: str) -> None:
    turn = {"id": "turn-1"}
    session = _session(_Owner(), AsyncMock(return_value={"result": {"turn": turn}}))
    for message in (
        _final_answer("turn-1", "done"),
        {
            "method": "thread/tokenUsage/updated",
            "params": {
                "turnId": "turn-1",
                "tokenUsage": {counter: {"inputTokens": 7, "outputTokens": 3}},
            },
        },
        {"method": "turn/completed", "params": {"turn": turn}},
    ):
        session._events.put_nowait(message)

    complete = (await _run_turn(session))[-1]
    assert complete.response == "done"
    assert complete.usage["model"] == "test-model"
    assert complete.usage["input_tokens"] == 7
    assert complete.usage["output_tokens"] == 3
