"""A message that a person sends while the GitHub Copilot SDK works on a turn."""

from __future__ import annotations

import asyncio
import sys
from types import SimpleNamespace
from typing import Any

import pytest

from omnigent._fork import copilot_live_messages, patches
from omnigent.harness_plugins import harness_capabilities
from omnigent.inner.copilot_executor import CopilotExecutor
from omnigent.inner.copilot_sdk_session import with_file_text
from omnigent.inner.executor import (
    ExecutorError,
    InjectionDeliveryAmbiguous,
    TextChunk,
    TurnComplete,
)
from omnigent.inner.native_attachments import FRAMEWORK_NOTICE_BLOCK_TYPE
from tests._helpers.asking_turn import AskingTurn
from tests.inner.test_copilot_executor import (
    _FakeEvent,
    _FakeSession,
    _install_fake_copilot,
    _user,
)

patches.install()

pytestmark = pytest.mark.asyncio


class _JsonRpcError(Exception):
    pass


class _Chat:
    """One turn that a test drives: what Copilot reports, and when it has answered."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.sdk = _install_fake_copilot(monkeypatch)
        monkeypatch.setattr(sys.modules["copilot"], "JsonRpcError", _JsonRpcError, raising=False)
        monkeypatch.setattr(copilot_live_messages, "_LOOK_S", 0.01)
        self.executor = CopilotExecutor(github_token="gho_x")
        self.hooks_run = True
        self.started = asyncio.Event()
        self.prompt_answered = asyncio.Event()
        self.sent: list[tuple[str, dict[str, Any]]] = []
        self.reply: str | Exception = "m1"
        self.events: list[Any] = []
        chat = self

        async def send_and_wait(session: _FakeSession, _prompt: str, **_: Any) -> _FakeEvent:
            chat.session = session
            if chat.hooks_run:
                await chat.executor._sdk.prompt_hook(None, None)
            chat.started.set()
            await chat.prompt_answered.wait()
            return _FakeEvent("ASSISTANT_MESSAGE", {"content": "first"})

        async def send(_session: _FakeSession, prompt: str, **options: Any) -> str:
            chat.sent.append((prompt, options))
            if isinstance(chat.reply, Exception):
                raise chat.reply
            return chat.reply

        monkeypatch.setattr(_FakeSession, "send_and_wait", send_and_wait)
        monkeypatch.setattr(_FakeSession, "send", send, raising=False)

    async def begin(self) -> None:
        async def turn() -> None:
            async for event in self.executor.run_turn([_user("hi")], [], "SYS"):
                self.events.append(event)

        self.turn = asyncio.create_task(turn())
        await asyncio.wait_for(self.started.wait(), 5)

    def report(self, *events: tuple[str, dict[str, Any]]) -> None:
        for name, data in events:
            for handler in list(self.session._handlers):
                handler(_FakeEvent(name, data))

    async def end(self) -> str:
        await asyncio.wait_for(self.turn, 5)
        await self.executor.close()
        return "".join(event.text for event in self.events if isinstance(event, TextChunk))


def _says(text: str) -> tuple[str, dict[str, Any]]:
    return ("ASSISTANT_MESSAGE_DELTA", {"deltaContent": text})


_TAKEN_UP = ("USER_MESSAGE", {"messageId": "m1"})
_IDLE: tuple[str, dict[str, Any]] = ("SESSION_IDLE", {})
# While a background shell of the turn still runs, Copilot reports only this.
_ASSISTANT_IDLE: tuple[str, dict[str, Any]] = ("ASSISTANT_IDLE", {})


@pytest.mark.parametrize("idle", [_IDLE, _ASSISTANT_IDLE])
@pytest.mark.parametrize("late", [False, True])
async def test_the_turn_stays_open_until_the_message_is_answered(
    monkeypatch: pytest.MonkeyPatch, late: bool, idle: tuple[str, dict[str, Any]]
) -> None:
    """Copilot takes it up in the turn, or in a run of its own when the turn was nearly over."""
    chat = _Chat(monkeypatch)
    await chat.begin()
    chat.report(_says("first"))

    assert await chat.executor.enqueue_session_message("conv1", "and this") is True

    if late:
        chat.report(idle)
        chat.prompt_answered.set()
        done, _ = await asyncio.wait({chat.turn}, timeout=0.05)
        assert not done
    chat.report(_TAKEN_UP, _says("second"), idle)
    chat.prompt_answered.set()

    assert await chat.end() == "first\n\nsecond"
    assert [type(event) for event in chat.events].count(TurnComplete) == 1
    assert chat.sent == [("and this", {"mode": "immediate"})]
    # The turn is over: the next message starts a new one.
    assert await chat.executor.enqueue_session_message("conv1", "later") is False


@pytest.mark.parametrize(
    ("reply", "kept"),
    [(_JsonRpcError("no"), True), (OSError("lost"), False), (TimeoutError(), False)],
)
async def test_only_a_refused_message_is_sent_again(
    monkeypatch: pytest.MonkeyPatch, reply: Exception, kept: bool
) -> None:
    chat = _Chat(monkeypatch)
    chat.reply = reply
    await chat.begin()
    if kept:
        assert await chat.executor.enqueue_session_message("conv1", "and this") is False
    else:
        with pytest.raises(InjectionDeliveryAmbiguous):
            await chat.executor.enqueue_session_message("conv1", "and this")
    chat.prompt_answered.set()
    await chat.end()
    assert isinstance(chat.events[-1], TurnComplete)


@pytest.mark.parametrize("why", ["mode command", "compact", "policy", "no hook yet", "no text"])
async def test_a_message_the_turn_may_not_take_waits_for_the_next_one(
    monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    chat = _Chat(monkeypatch)
    chat.hooks_run = why != "no hook yet"
    asked: list[str] = []

    async def evaluate(_phase: str, data: dict[str, Any]) -> SimpleNamespace:
        asked.append(data.get("last_user_message", ""))
        denied = data.get("last_user_message") == "secret"
        return SimpleNamespace(action="POLICY_ACTION_DENY" if denied else "", reason="")

    chat.executor._policy_evaluator = evaluate
    await chat.begin()
    text = {"mode command": " /permissions allow-all", "compact": "/compact", "policy": "secret"}

    content = "" if why == "no text" else text.get(why, "and this")
    assert await chat.executor.enqueue_session_message("conv1", content) is False

    # A later message waits too, so that they arrive in the order they were sent.
    await chat.executor._sdk.prompt_hook(None, None)
    assert await chat.executor.enqueue_session_message("conv1", "and that") is False
    assert chat.sent == []
    assert ("secret" in asked) is (why == "policy")
    chat.prompt_answered.set()
    await chat.end()


@pytest.mark.parametrize("how", ["card", "policy", "card during the check"])
async def test_no_message_joins_a_turn_that_waits_for_a_person(
    monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    chat = _Chat(monkeypatch)
    await chat.begin()
    turn = AskingTurn(chat.executor, "conv1")

    async def evaluate(_phase: str, _data: dict[str, Any]) -> SimpleNamespace:
        await turn.ask("card")
        return SimpleNamespace(action="", reason="")

    if how == "card during the check":
        chat.executor._policy_evaluator = evaluate
    else:
        await turn.ask(how)
    assert not await turn.message("Beside the question")
    await turn.answer()
    # It must not overtake the one that waits for the next turn.
    assert not await turn.message("Behind it")
    assert chat.sent == []
    turn.end()
    chat.prompt_answered.set()
    await chat.end()


async def test_an_image_goes_along(monkeypatch: pytest.MonkeyPatch) -> None:
    chat = _Chat(monkeypatch)
    await chat.begin()
    # The adapter drops what is not text for an executor that does not ask for the blocks.
    assert chat.executor.preserves_message_content_blocks()
    content = [
        {"type": "input_text", "text": "see"},
        {"type": "input_image", "image_url": "data:image/png;base64,AAAA"},
    ]
    assert await chat.executor.enqueue_session_message("conv1", content) is True
    image = {"type": "blob", "data": "AAAA", "mimeType": "image/png"}
    assert chat.sent == [("see", {"mode": "immediate", "attachments": [image]})]
    chat.report(_TAKEN_UP, _IDLE)
    chat.prompt_answered.set()
    await chat.end()


async def test_the_notes_of_the_server_go_to_the_hook_and_not_into_the_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    chat = _Chat(monkeypatch)
    await chat.begin()
    note = {"type": FRAMEWORK_NOTICE_BLOCK_TYPE, "context": "Sent by another person."}
    content = [note, {"type": "input_text", "text": "and this"}]
    assert await chat.executor.enqueue_session_message("conv1", content) is True
    assert chat.sent == [("and this", {"mode": "immediate"})]
    given = await chat.executor._sdk.prompt_hook(None, None)
    assert given == {"additionalContext": "Sent by another person."}
    chat.report(_TAKEN_UP, _IDLE)
    chat.prompt_answered.set()
    await chat.end()


async def test_the_notes_of_a_refused_message_do_not_go_to_the_next_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    chat = _Chat(monkeypatch)
    chat.reply = _JsonRpcError("no")
    await chat.begin()
    note = {"type": FRAMEWORK_NOTICE_BLOCK_TYPE, "context": "Sent by another person."}
    content = [note, {"type": "input_text", "text": "and this"}]
    assert await chat.executor.enqueue_session_message("conv1", content) is False
    assert await chat.executor._sdk.prompt_hook(None, None) is None
    chat.prompt_answered.set()
    await chat.end()


async def test_a_stop_ends_the_wait_for_the_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    chat = _Chat(monkeypatch)
    await chat.begin()
    await chat.executor.enqueue_session_message("conv1", "and this")
    chat.prompt_answered.set()
    await asyncio.wait({chat.turn}, timeout=0.05)
    await chat.executor.interrupt_session("conv1")
    await chat.end()
    assert isinstance(chat.events[-1], ExecutorError)


@pytest.mark.parametrize(
    ("then", "said"),
    [
        ([_TAKEN_UP, ("SESSION_ERROR", {"message": "no quota"})], "no quota"),
        ([], "send the message again"),
    ],
)
async def test_a_message_without_an_answer_ends_the_turn_with_the_reason(
    monkeypatch: pytest.MonkeyPatch, then: list[tuple[str, dict[str, Any]]], said: str
) -> None:
    chat = _Chat(monkeypatch)
    monkeypatch.setattr(copilot_live_messages, "_TAKE_UP_S", 60.0 if then else 0.0)
    await chat.begin()
    await chat.executor.enqueue_session_message("conv1", "and this")
    chat.report(_IDLE)
    chat.prompt_answered.set()
    await asyncio.sleep(0)
    chat.report(*then)
    await asyncio.wait_for(chat.turn, 5)
    assert isinstance(chat.events[-1], ExecutorError)
    assert said in chat.events[-1].message

    # Copilot named no message as taken up: from now on each one waits for the next turn.
    chat.started.clear()
    chat.prompt_answered.clear()
    await chat.begin()
    accepted = await chat.executor.enqueue_session_message("conv1", "and this")
    assert accepted is bool(then)
    chat.report(_TAKEN_UP, _IDLE)
    chat.prompt_answered.set()
    await chat.end()
    assert isinstance(chat.events[-1], TurnComplete)


async def test_autopilot_answers_until_it_stops(monkeypatch: pytest.MonkeyPatch) -> None:
    chat = _Chat(monkeypatch)
    chat.executor._sdk.execution = "autopilot"
    await chat.begin()
    await chat.executor.enqueue_session_message("conv1", "and this")
    chat.prompt_answered.set()
    chat.report(_TAKEN_UP, _ASSISTANT_IDLE, ("SESSION_IDLE", {"mode": "autopilot"}))
    done, _ = await asyncio.wait({chat.turn}, timeout=0.05)
    assert not done
    chat.report(_says("second"), ("SESSION_AUTOPILOT_STOPPED", {}))
    assert await chat.end() == "second"


async def test_the_executor_says_what_it_takes() -> None:
    executor = CopilotExecutor(github_token="gho_x")
    assert executor.supports_live_message_queue()
    declared = harness_capabilities()["copilot"]
    assert declared.steering and declared.live_queue
    assert executor.supports_streaming()
    assert executor.supports_tool_calling()
    assert executor.handles_tools_internally()


async def test_text_blocks_are_joined_as_before() -> None:
    blocks = [{"type": "input_text", "text": "one"}, {"type": "input_text", "text": "two"}]
    assert with_file_text([{"role": "user", "content": blocks}])[0]["content"] == "one\ntwo"
