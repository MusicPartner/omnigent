"""``/compact`` in a session of the GitHub Copilot SDK."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from omnigent._fork import patches
from omnigent._fork.copilot_commands import NOTHING_TO_COMPACT
from omnigent.inner.copilot_executor import CopilotExecutor
from omnigent.inner.executor import (
    CompactionComplete,
    ExecutorConfig,
    ExecutorError,
    TurnComplete,
)
from tests.inner.test_copilot_executor import (
    _ev,
    _FakeEvent,
    _FakeSession,
    _install_fake_copilot,
    _user,
)

patches.install()

pytestmark = pytest.mark.asyncio


@pytest.fixture
def compactions(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """What each compaction of the fake runtime does: raise, or report this summary."""
    outcomes: list[Any] = []

    def rpc(session: _FakeSession) -> SimpleNamespace:
        async def compact(*, timeout: float) -> None:
            assert timeout > 0
            outcome = outcomes.pop(0)
            if isinstance(outcome, Exception):
                raise outcome
            event = _FakeEvent(
                "SESSION_COMPACTION_COMPLETE",
                {"success": True, "summaryContent": outcome, "postCompactionTokens": 42},
            )
            for handler in list(session._handlers):
                handler(event)

        return SimpleNamespace(history=SimpleNamespace(compact=compact))

    monkeypatch.setattr(_FakeSession, "rpc", property(rpc), raising=False)
    return outcomes


async def _turn(executor: CopilotExecutor, *texts: str) -> list[Any]:
    return [event async for event in executor.run_turn([_user(t) for t in texts], [], "SYS")]


async def test_compact_calls_the_runtime_and_sends_no_prompt(
    monkeypatch: pytest.MonkeyPatch, compactions: list[Any]
) -> None:
    state = _install_fake_copilot(monkeypatch, [[_ev("ASSISTANT_MESSAGE", content="hello")]])
    executor = CopilotExecutor(github_token="gho_x")
    await _turn(executor, "hi")
    compactions.append("what was said")

    events = await _turn(executor, "hi", "/compact")

    summaries = [event for event in events if isinstance(event, CompactionComplete)]
    assert [(each.summary, each.token_count) for each in summaries] == [("what was said", 42)]
    assert isinstance(events[-1], TurnComplete)
    assert state["sent"] == ["hi"]
    await executor.close()


async def test_a_failed_compaction_leaves_the_session_open(
    monkeypatch: pytest.MonkeyPatch, compactions: list[Any]
) -> None:
    answer = [_ev("ASSISTANT_MESSAGE", content="hello")]
    state = _install_fake_copilot(monkeypatch, [answer, answer])
    executor = CopilotExecutor(github_token="gho_x")
    await _turn(executor, "hi")
    compactions.append(RuntimeError("Nothing to compact"))

    events = await _turn(executor, "hi", "/compact")
    await _turn(executor, "hi", "/compact", "go on")

    assert not [e for e in events if isinstance(e, CompactionComplete | ExecutorError)]
    # The next message goes to the same session, without the chat before it.
    assert state["sent"] == ["hi", "go on"]
    assert len(state["create_kwargs"]) == 1
    await executor.close()


async def test_a_client_that_has_read_nothing_has_nothing_to_compact(
    monkeypatch: pytest.MonkeyPatch, compactions: list[Any]
) -> None:
    state = _install_fake_copilot(monkeypatch, [[_ev("ASSISTANT_MESSAGE", content="hello")]])
    executor = CopilotExecutor(github_token="gho_x")

    events = await _turn(executor, "hi", "/compact")
    assert events[-1].response == NOTHING_TO_COMPACT
    assert state["sent"] == []

    # The next message still brings the whole chat along.
    await _turn(executor, "hi", "/compact", "go on")
    assert "Conversation so far:" in state["sent"][0]
    await executor.close()


@pytest.mark.parametrize(
    "change", [{"model": "gpt-other"}, {"extra": {"reasoning_effort": "high"}}]
)
async def test_compact_after_a_model_or_effort_change_works_on_the_open_session(
    monkeypatch: pytest.MonkeyPatch, compactions: list[Any], change: dict[str, Any]
) -> None:
    """Closing the session that has read the chat would leave nothing to compact."""
    answer = [_ev("ASSISTANT_MESSAGE", content="hello")]
    state = _install_fake_copilot(monkeypatch, [answer, answer])
    executor = CopilotExecutor(github_token="gho_x")
    await _turn(executor, "hi")
    compactions.append("what was said")
    config = ExecutorConfig(**change)

    async def changed(*texts: str) -> list[Any]:
        messages = [_user(text) for text in texts]
        return [event async for event in executor.run_turn(messages, [], "NEW SYS", config)]

    events = await changed("hi", "/compact")
    assert [e.summary for e in events if isinstance(e, CompactionComplete)] == ["what was said"]
    assert len(state["create_kwargs"]) == 1

    # The choice counts from the next message, which brings the whole chat along.
    await changed("hi", "/compact", "go on")
    assert len(state["create_kwargs"]) == 2
    assert "Conversation so far:" in state["sent"][-1]
    await executor.close()
