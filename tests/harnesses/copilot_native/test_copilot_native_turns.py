"""A changed model and a fork's history on their way to native Copilot, and back to the web.

The executor, the launch config, the mirror and the server's event builder are real; the
terminal is :class:`_Copilot`, which records what Copilot CLI 1.0.129 was seen to record.
"""

from __future__ import annotations

import asyncio
import json
import re
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import httpx
import pytest

from omnigent._fork import copilot_native_pane as pane
from omnigent._fork import copilot_native_turns as turns
from omnigent._fork.copilot_native_launch import NativeLaunch, current_launch
from omnigent.entities.conversation import Conversation, ErrorData
from omnigent.errors import OmnigentError
from omnigent.harness_capabilities import ForkHistory
from omnigent.harnesses.copilot_native import bridge, forwarder
from omnigent.inner import copilot_native_executor as cne
from omnigent.inner.copilot_provider import copilot_route
from omnigent.inner.executor import (
    ExecutorConfig,
    ExecutorError,
    InjectionDeliveryAmbiguous,
    TurnComplete,
)
from omnigent.runner.native import orchestration
from omnigent.server.routes._sessions import common
from omnigent.server.routes._sessions import orchestration as session_routes
from omnigent.server.routes._sessions.helpers import _parse_external_conversation_item
from omnigent.server.routes._sessions.orchestration import _build_native_terminal_message_event
from omnigent.server.schemas import SessionEventInput
from omnigent.spec.types import AgentSpec, ExecutorSpec
from omnigent.stores.conversation_store import FORK_CARRY_HISTORY_LABEL_KEY

SESSION = "conv_copilot"
_BUSY = "❯ \n ● Working · 111 B          ctrl+c interrupt"
_QUESTION = "╭───\n│ Run it?\n│ enter to select · esc to cancel\n╰───"
_EARLIER = [
    {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Plan A?"}]},
    {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "Yes."}]},
]


class _Copilot:
    """The terminal: what it was sent, what it recorded, and how long its turn still runs."""

    def __init__(self) -> None:
        self.bridge_dir = bridge.bridge_dir_for_session_id(SESSION)
        self.bridge_dir.mkdir(parents=True)
        self.events_file = bridge.copilot_events_file(
            bridge.copilot_session_id_for_conversation(SESSION)
        )
        self.sent: list[str] = []
        self.stops_known: list[str | None] = []
        self.model = ""
        self.ran: list[tuple[str, str]] = []
        self.busy_polls = 0
        self.busy_pane = _BUSY
        self.writes_late = False
        self.fails = False
        self._queued: list[str] = []
        self._unwritten: list[str] = []
        self._started = False
        self.executor = cne.CopilotNativeExecutor(bridge_dir=self.bridge_dir)

    async def launch(
        self,
        model: str | None = None,
        *,
        args: list[str] | None = None,
        fork: bool = False,
        items: list[Any] | None = None,
        connection: tuple[dict[str, Any], ...] | None = None,
    ) -> None:
        """(Re)launch as the runner does; ``items=None`` makes the history unreadable."""

        def answer(request: httpx.Request) -> httpx.Response:
            if "/resources/files/" in request.url.path:
                if request.url.path.endswith("/content"):
                    return httpx.Response(200, content=b"zip bytes")
                return httpx.Response(200, json={"name": "data.zip"})
            if request.url.path.endswith("/items"):
                return httpx.Response(
                    200 if items is not None else 500, json={"data": items, "has_more": False}
                )
            labels = {FORK_CARRY_HISTORY_LABEL_KEY: "1"} if fork else {}
            session = {"labels": labels, "model_override": model, "terminal_launch_args": args}
            return httpx.Response(200, json=session)

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(answer), base_url="http://server.example.com"
        ) as client:
            route = copilot_route("https://gateway.example.com", "secret", connection or ())
            checked = {"terminal_launch_args": args}
            token = current_launch.set(
                NativeLaunch(checked, route if connection is not None else None)
            )
            try:
                await orchestration._pi_native_launch_config(
                    session_id=SESSION, server_client=client, harness="copilot-native"
                )
            finally:
                current_launch.reset(token)
        self._started = False
        self._unwritten = []
        self.changes_model(args[-1] if args else model or "default", source="startup")

    def record(self, kind: str, **data: Any) -> None:
        self._unwritten.append(json.dumps({"type": kind, "data": data, "id": "r"}) + "\n")
        # Copilot writes nothing before the first message of a launch.
        self._started = self._started or kind == "user.message"
        if self._started and not self.writes_late:
            self.events_file.parent.mkdir(parents=True, exist_ok=True)
            with open(self.events_file, "a", encoding="utf-8") as log:
                log.writelines(self._unwritten)
            self._unwritten = []

    def changes_model(self, model: str, source: str = "model_picker") -> None:
        self.model = model
        self.record("session.model_change", newModel=model, providerId="own", source=source)

    def inject(self, bridge_dir: Path, *, content: str, opens_turn: bool = True) -> None:
        assert bridge_dir == self.bridge_dir
        assert opens_turn is not content.startswith("/model ")
        if self.fails:
            raise RuntimeError("the terminal is gone")
        self.sent.append(content)
        self.stops_known.append(pane._stop_before_wait.pop(bridge_dir, None))
        if opens_turn:
            self.ran.append((content, self.model))
            self.record("user.message", content=content)
        elif self.busy_polls:
            self._queued.append(content)
        else:
            self._switch(content)

    def _switch(self, command: str) -> None:
        model = command.removeprefix("/model ")
        if model != "unknown":
            self.changes_model(model, source="model_command")

    def pane(self, bridge_dir: Path) -> str:
        if self.busy_polls:
            self.busy_polls -= 1
            if self.writes_late:
                self.writes_late = False
                self.record("assistant.turn_start")
            return self.busy_pane
        while self._queued:
            self._switch(self._queued.pop())
        return "❯ \n Interactive · Manual Approval · / commands"

    def stop(self) -> None:
        """The web's Stop: it leaves its mark, ends the turn and drops what is queued."""
        (self.bridge_dir / pane._STOP_FILE).write_text("stopped", encoding="utf-8")
        self.busy_polls = 0
        self._queued = []

    async def say(self, text: str, model: str | None = None) -> Any:
        """Send one web message; return the event that ends it."""
        config = ExecutorConfig(model=model)
        message = {"role": "user", "content": [{"type": "input_text", "text": text}]}
        (event,) = [e async for e in self.executor.run_turn([message], [], "", config)]
        return event


@pytest.fixture
def copilot(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Copilot:
    monkeypatch.setattr(bridge, "_BRIDGE_ROOT", tmp_path / "bridge")
    monkeypatch.setenv("COPILOT_HOME", str(tmp_path / "copilot"))
    monkeypatch.setenv("OMNIGENT_RUNNER_WORKSPACE", str(tmp_path))
    monkeypatch.setattr(turns, "_CONFIRM_S", 0.1)
    monkeypatch.setattr(turns, "_POLL_S", 0.001)
    fake = _Copilot()
    monkeypatch.setattr(cne, "wait_for_ready", lambda bridge_dir: True)
    monkeypatch.setattr(cne, "inject_user_message", fake.inject)
    monkeypatch.setattr(bridge, "capture_copilot_pane", fake.pane)
    return fake


@pytest.mark.parametrize(
    ("launched", "in_terminal", "picked", "sent"),
    [
        pytest.param(None, None, None, ["hi"], id="no-pick"),
        pytest.param("m1", None, "m1", ["hi"], id="unchanged"),
        pytest.param("m1", None, "m2", ["/model m2", "hi"], id="changed"),
        pytest.param(None, None, "m2", ["/model m2", "hi"], id="first-pick"),
        pytest.param(None, None, "default", ["hi"], id="copilots-own-default"),
        pytest.param("m1", "m2", "m1", ["hi"], id="terminal-change-is-kept"),
        pytest.param("m1", "m2", "m2", ["hi"], id="terminal-has-it-already"),
        pytest.param("m1", "m2", "own/m2", ["hi"], id="terminal-has-the-providers-model"),
    ],
)
async def test_a_model_picked_in_the_web_is_set_once_before_the_next_message(
    launched: str | None,
    in_terminal: str | None,
    picked: str | None,
    sent: list[str],
    copilot: _Copilot,
) -> None:
    await copilot.launch(launched)
    await copilot.say("first", launched)
    if in_terminal:
        copilot.changes_model(in_terminal)
    assert isinstance(await copilot.say("hi", picked), TurnComplete)
    assert isinstance(await copilot.say("again", picked), TurnComplete)
    assert copilot.sent == ["first", *sent, "again"]


async def test_a_model_of_an_earlier_launch_is_not_the_current_one(copilot: _Copilot) -> None:
    await copilot.launch("m1")
    await copilot.say("one", "m1")
    await copilot.say("two", "m2")
    await copilot.launch("m1")
    await copilot.say("three", "m1")
    await copilot.say("four", "m2")
    await copilot.launch("m1")
    await copilot.say("five", "m2")
    assert copilot.sent == [
        *("one", "/model m2", "two", "three", "/model m2", "four", "/model m2", "five")
    ]


async def test_a_message_is_held_back_until_its_model_or_one_from_the_terminal_is_set(
    copilot: _Copilot,
) -> None:
    await copilot.launch("m1")
    await copilot.say("first", "m1")
    for _ in range(2):
        refused = await copilot.say("hi", "unknown")
        assert isinstance(refused, ExecutorError)
        assert "did not confirm the change to unknown" in refused.message
        assert "restart" not in refused.message.lower()
        assert refused.code == "model_change_not_applied"
        # The server keeps an undelivered message in the chat, and the executor lives on.
        assert (refused.undelivered, refused.preserve_session) == (True, True)
    assert copilot.sent == ["first", "/model unknown", "/model unknown"]

    copilot.changes_model("m3")
    assert isinstance(await copilot.say("hi", "unknown"), TurnComplete)
    assert copilot.sent[3:] == ["hi"]


async def test_the_first_message_of_a_launch_does_not_wait_for_a_record(copilot: _Copilot) -> None:
    await copilot.launch("m1")
    assert isinstance(await copilot.say("hi", "unknown"), TurnComplete)
    # Now there are records, and they say that Copilot did not take the model.
    assert isinstance(await copilot.say("again", "unknown"), ExecutorError)
    assert copilot.sent == ["/model unknown", "hi", "/model unknown"]


async def test_a_first_message_that_may_have_arrived_is_reported(
    copilot: _Copilot, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unsure(*_args: object, **_options: object) -> None:
        raise InjectionDeliveryAmbiguous("Your message may not have been sent")

    await copilot.launch("m1")
    monkeypatch.setattr(cne, "inject_user_message", unsure)
    for model in (None, "m1"):
        failed = await copilot.say("hi", model)
        assert isinstance(failed, ExecutorError)
        assert failed.message == "Your message may not have been sent"


async def test_a_change_that_never_reached_the_terminal_is_sent_again(copilot: _Copilot) -> None:
    await copilot.launch("m1")
    copilot.fails = True
    failed = await copilot.say("hi", "m2")
    assert isinstance(failed, ExecutorError)
    assert failed.undelivered and "the terminal is gone" in failed.message
    copilot.fails = False
    await copilot.say("hi", "m2")
    assert copilot.sent == ["/model m2", "hi"]


async def test_a_message_stopped_while_it_waits_for_the_change_is_not_sent(
    copilot: _Copilot,
) -> None:
    await copilot.launch("m1")
    await copilot.say("first", "m1")
    copilot.busy_polls = 1_000_000
    held = asyncio.create_task(copilot.say("hi", "m2"))
    while not copilot._queued:
        await asyncio.sleep(0.001)
    copilot.stop()
    stopped = await held
    assert isinstance(stopped, ExecutorError)
    assert stopped.undelivered and "You stopped GitHub Copilot" in stopped.message
    assert isinstance(await copilot.say("hi", "m2"), TurnComplete)
    assert copilot.sent == ["first", "/model m2", "/model m2", "hi"]


async def test_a_restart_during_the_wait_starts_the_new_launch_afresh(copilot: _Copilot) -> None:
    await copilot.launch("m1")
    await copilot.say("one", "m2")
    copilot.busy_polls = 1_000_000
    held = asyncio.create_task(copilot.say("two", "m3"))
    while not copilot._queued:
        await asyncio.sleep(0.001)
    await copilot.launch("m1")
    copilot.stop()
    assert isinstance(await held, ExecutorError)
    await copilot.say("three", "m1")
    await copilot.say("four", "m2")
    assert copilot.sent[3:] == ["three", "/model m2", "four"]


async def test_a_stop_before_the_typing_is_left_to_the_delivery(
    copilot: _Copilot, monkeypatch: pytest.MonkeyPatch
) -> None:
    def stopped_at_startup(bridge_dir: Path) -> bool:
        copilot.stop()
        return True

    monkeypatch.setattr(cne, "wait_for_ready", stopped_at_startup)
    await copilot.launch(fork=True, items=_EARLIER)
    await copilot.say("Go on.")
    # The delivery ends the turn when this is no longer the last Stop.
    assert copilot.stops_known == [""]


@pytest.mark.parametrize("fork", [False, True], ids=["model-change", "fork-history"])
async def test_no_terminal_input_when_readiness_times_out(
    copilot: _Copilot, monkeypatch: pytest.MonkeyPatch, fork: bool
) -> None:
    monkeypatch.setattr(cne, "wait_for_ready", lambda _bridge: False)
    await copilot.launch("m1", fork=fork, items=_EARLIER if fork else [])
    result = await copilot.say("Go on.", None if fork else "m2")
    assert isinstance(result, ExecutorError)
    assert result.undelivered and result.preserve_session
    assert "terminal did not become ready" in result.message
    assert copilot.sent == []


@pytest.mark.parametrize("ends", ["refused", "raised"])
async def test_a_message_that_was_not_typed_leaves_no_stop_for_the_next_one(
    copilot: _Copilot, monkeypatch: pytest.MonkeyPatch, ends: str
) -> None:
    def ready(bridge_dir: Path) -> bool:
        # As the real one does.
        pane._stop_before_wait[bridge_dir] = pane._last_stop(bridge_dir)
        return True

    monkeypatch.setattr(cne, "wait_for_ready", ready)
    if ends == "refused":
        await copilot.launch("m1", connection=({"id": "m1"}, {"id": "m2"}))
        assert isinstance(await copilot.say("hi", "m2"), ExecutorError)
    else:
        await copilot.launch("m1")
        monkeypatch.setattr(cne, "_latest_user_text", Mock(side_effect=ValueError))
        with pytest.raises(ValueError):
            await copilot.say("hi", "m1")
        monkeypatch.undo()
    assert copilot.sent == []
    assert copilot.bridge_dir not in pane._stop_before_wait


async def test_a_second_message_waits_for_its_own_model_before_the_first_record(
    copilot: _Copilot,
) -> None:
    await copilot.launch("m1")
    copilot.writes_late = True
    await copilot.say("one", "m2")
    copilot.busy_polls = 5
    assert isinstance(await copilot.say("two", "m3"), TurnComplete)
    assert copilot.ran == [("one", "m2"), ("two", "m3")]


@pytest.mark.parametrize("screen", [_BUSY, _QUESTION], ids=["working", "asking"])
async def test_during_a_turn_the_message_waits_for_the_change_and_keeps_its_place(
    screen: str, copilot: _Copilot, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The turn outlasts the time an idle Copilot gets to confirm. Each look at the screen
    # takes a hundredth of that test clock's second, however slow this machine is.
    now = [0.0]

    def look(bridge_dir: Path) -> str:
        now[0] += 0.01
        return copilot.pane(bridge_dir)

    monkeypatch.setattr(turns, "time", SimpleNamespace(monotonic=lambda: now[0]))
    monkeypatch.setattr(bridge, "capture_copilot_pane", look)
    await copilot.launch("m1")
    await copilot.say("zero", "m1")
    copilot.busy_polls, copilot.busy_pane = 30, screen
    first = asyncio.create_task(copilot.say("first", "m2"))
    while len(copilot.sent) < 2:
        await asyncio.sleep(0.001)
    assert await copilot.executor.enqueue_session_message("main", "second")
    assert isinstance(await first, TurnComplete)
    assert copilot.sent == ["zero", "/model m2", "first", "second"]


async def test_a_turn_that_does_not_end_does_not_hold_the_message_forever(
    copilot: _Copilot, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(turns, "_HOLD_S", 0.05)
    await copilot.launch("m1")
    await copilot.say("first", "m1")
    copilot.busy_polls = 1_000_000
    assert isinstance(await copilot.say("hi", "m2"), ExecutorError)
    assert copilot.sent == ["first", "/model m2"]


def _mirrored(content: str) -> str:
    event = {"type": "user.message", "id": "u1", "data": {"content": content}}
    item = forwarder._event_to_item(event, "copilot")
    assert item is not None
    return item.item_data["content"][0]["text"]


async def test_a_fork_tells_its_history_once_and_the_web_shows_only_the_message(
    copilot: _Copilot,
) -> None:
    await copilot.launch(fork=True, items=_EARLIER)
    copilot.fails = True
    assert isinstance(await copilot.say("Go on."), ExecutorError)
    copilot.fails = False
    await copilot.say("Go on.")
    await copilot.say("And then?")
    await copilot.launch(fork=True, items=_EARLIER)
    await copilot.say("Back again.")

    first, *later = copilot.sent
    assert "You: Plan A?\n\nAssistant: Yes." in first
    assert first.endswith("\n\nGo on.")
    assert later == ["And then?", "Back again."]
    assert _mirrored(first) == "Go on."


async def test_a_fork_is_told_the_earlier_files_even_when_its_history_is_cut(
    copilot: _Copilot,
) -> None:
    attached = {"type": "input_file", "file_id": "file_zip", "filename": "data.zip"}
    long = {"type": "output_text", "text": "x" * 40_000}
    items = [
        {"type": "message", "role": "user", "content": [attached]},
        {"type": "message", "role": "assistant", "content": [long]},
    ]
    await copilot.launch(fork=True, items=items)
    await copilot.say("Open it.")

    [message] = copilot.sent
    [path] = re.findall(r"\[Attached: (.+?)\]", message)
    assert Path(path).read_bytes() == b"zip bytes"
    assert _mirrored(message) == "Open it."


@pytest.mark.parametrize(
    ("fork", "items"),
    [(False, _EARLIER), (True, []), (True, None)],
    ids=["no-fork", "empty-history", "unreadable-history"],
)
async def test_without_a_history_the_message_goes_as_it_was_written(
    fork: bool, items: list[Any] | None, copilot: _Copilot
) -> None:
    await copilot.launch(fork=fork, items=items)
    await copilot.say("hi")
    assert copilot.sent == ["hi"]


async def test_a_fork_with_another_model_switches_before_its_history(copilot: _Copilot) -> None:
    await copilot.launch("m1", fork=True, items=_EARLIER)
    await copilot.say("Go on.", "m2")
    command, message = copilot.sent
    assert command == "/model m2"
    assert "Plan A?" in message


@pytest.mark.parametrize(
    ("history", "kept"),
    [
        pytest.param(
            "You: oldest\n\nAssistant: " + "ä€\n\n" * 3_000 + "\n\nYou: newer\n\nAssistant: new",
            "You: newer\n\nAssistant: new",
            id="from-the-next-message",
        ),
        pytest.param("You: oldest\n\nYou: " + "ä€" * 10_000, "ä€" * 3_000, id="one-long-message"),
    ],
)
def test_a_long_history_keeps_its_newest_messages_within_copilots_limit(
    history: str, kept: str
) -> None:
    message = turns._with_history(history, "Go on.")
    assert message is not None
    assert len(message.encode()) <= turns._MAX_MESSAGE_BYTES
    assert "oldest" not in message
    told = message[message.index(turns._LEFT_OUT) + len(turns._LEFT_OUT) :]
    # A cut inside a character drops the rest of it.
    assert told.removeprefix("€").startswith(kept)
    assert _mirrored(message) == "Go on."


async def test_a_first_message_that_leaves_no_room_goes_alone_and_the_history_follows(
    copilot: _Copilot,
) -> None:
    long_history = [{**_EARLIER[0], "content": "x" * 5_000}]
    await copilot.launch(fork=True, items=long_history)
    long_text = "y" * (turns._MAX_MESSAGE_BYTES - 500)
    await copilot.say(long_text)
    await copilot.say("Go on.")
    assert copilot.sent[0] == long_text
    assert "x" * 5_000 in copilot.sent[1]


def test_a_message_about_the_history_tag_is_mirrored_as_written() -> None:
    text = "What does <omnigent_fork_history> mean?"
    assert _mirrored(text) == text


class _Web:
    """The server's side of the mirror: the models and notices it was sent."""

    def __init__(self) -> None:
        self.models: list[str] = []
        self.notices: list[str] = []
        self.fails = False

    def _answer(self, request: httpx.Request) -> httpx.Response:
        event = json.loads(request.content)
        if event["type"] != "external_session_usage" and self.fails:
            return httpx.Response(500)
        if event["type"] == "external_model_change":
            self.models.append(event["data"]["model"])
        elif event["type"] == "external_conversation_item":
            item = _parse_external_conversation_item(SessionEventInput(**event))
            assert isinstance(item.data, ErrorData)
            assert item.data.level == "info"
            self.notices.append(item.data.message.partition(",")[0])
        return httpx.Response(202, json={})

    async def answered(self, *models: str) -> None:
        """Mirror the usage record of one model call per model."""
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(self._answer), base_url="http://server.example.com"
        ) as client:
            for model in models:
                await forwarder._post_external_session_usage(
                    client,
                    session_id=SESSION,
                    state=forwarder._ForwardState(seen_uuids=[]),
                    usage=forwarder._UsageRecord("u", 1, 1, 0, 0, model),
                )


async def test_the_web_shows_the_model_that_answered(copilot: _Copilot) -> None:
    web = _Web()
    await copilot.launch("m1")
    await copilot.say("hi", "m1")
    web.fails = True
    await web.answered("m1")
    web.fails = False
    await web.answered("m1", "m1")
    await copilot.say("hi", "m2")
    await web.answered("m2")
    assert (web.models, web.notices) == (["m1", "m2"], [])


async def test_an_answer_mirrored_after_the_next_switch_is_no_other_model(
    copilot: _Copilot,
) -> None:
    web = _Web()
    await copilot.launch("m1")
    await copilot.say("hi", "m1")
    # The switch for the next message, which the executor has not seen confirmed yet.
    copilot.changes_model("own/m2", source="model_command")
    await web.answered("m1")
    await copilot.say("hi", "own/m2")
    await web.answered("m2")
    assert (web.models, web.notices) == (["m1", "m2"], [])


_CONNECTION = (
    {"id": "openai:gpt-a", "wire_api": "responses", "default": True},
    {"id": "openai:gpt-b", "wire_api": "responses"},
    {"id": "anthropic:claude-opus-9", "wire_api": "chat"},
)


@pytest.mark.parametrize(
    ("picked", "model"),
    [
        ("gpt-b", "openai:gpt-b"),
        ("opus", "anthropic:claude-opus-9"),
        ("not-listed", "not-listed"),
    ],
)
async def test_another_connection_model_waits_for_a_restart(
    picked: str, model: str, copilot: _Copilot
) -> None:
    """The CLI has no ``/model`` on a provider of ours."""
    await copilot.launch("gpt-a", connection=_CONNECTION)
    assert isinstance(await copilot.say("one", "gpt-a"), TurnComplete)
    second = await copilot.say("two", picked)
    assert isinstance(second, ExecutorError)
    assert second.undelivered and f"Restart the session to use {model}" in second.message
    assert "secret" not in (copilot.bridge_dir / turns._LAUNCH_FILE).read_text(encoding="utf-8")
    await copilot.say("three", "gpt-a")
    await copilot.launch(picked, connection=_CONNECTION)
    assert isinstance(await copilot.say("four", picked), TurnComplete)
    assert copilot.sent == ["one", "three", "four"]


@pytest.mark.parametrize("connection", [_CONNECTION, ()], ids=["listed", "no-models-listed"])
async def test_the_first_message_on_a_connection_never_goes_to_the_old_model(
    connection: tuple[dict[str, Any], ...], copilot: _Copilot
) -> None:
    await copilot.launch("openai:gpt-a", connection=connection)
    assert isinstance(await copilot.say("one", "openai:gpt-b"), ExecutorError)
    assert copilot.sent == []


async def test_the_default_of_a_connection_can_be_picked_at_once(copilot: _Copilot) -> None:
    await copilot.launch(None, connection=_CONNECTION)
    assert isinstance(await copilot.say("one", "gpt-a"), TurnComplete)
    assert copilot.sent == ["one"]


async def test_auto_on_a_connection_is_its_default(copilot: _Copilot) -> None:
    web = _Web()
    await copilot.launch("auto", connection=_CONNECTION)
    for text in ("one", "two"):
        assert isinstance(await copilot.say(text, "auto"), TurnComplete)
        await web.answered("openai:gpt-a")
    assert copilot.sent == ["one", "two"]
    assert (web.models, web.notices) == (["openai:gpt-a"], [])


async def test_a_model_set_in_the_terminal_ends_the_wait_for_a_restart(copilot: _Copilot) -> None:
    await copilot.launch("gpt-a", connection=_CONNECTION)
    await copilot.say("one", "gpt-a")
    assert isinstance(await copilot.say("two", "opus"), ExecutorError)
    copilot.changes_model("openai:gpt-b")
    assert isinstance(await copilot.say("two", "opus"), TurnComplete)
    assert copilot.sent == ["one", "two"]


async def test_the_chat_says_once_that_another_model_than_the_chosen_one_answers(
    copilot: _Copilot,
) -> None:
    web = _Web()
    await copilot.launch("m1")
    await copilot.say("hi", "m1")
    copilot.changes_model("m3")
    for _ in range(2):
        await copilot.say("hi", "m1")
        await web.answered("m3")
    assert (web.models, web.notices) == (["m3"], ["GitHub Copilot is using m3"])


@pytest.mark.parametrize(
    ("args", "picked", "current"),
    [(None, "unknown", "m1"), (["--model", "m9"], "m1", "m9")],
    ids=["refused-first-pick", "launch-argument"],
)
async def test_the_chat_says_when_a_launch_did_not_get_the_chosen_model(
    args: list[str] | None, picked: str, current: str, copilot: _Copilot
) -> None:
    web = _Web()
    await copilot.launch("m1", args=args)
    await copilot.say("hi", picked)
    await web.answered(current)
    assert copilot.sent[-1] == "hi"
    assert (web.models, web.notices) == ([current], [f"GitHub Copilot is using {current}"])


@pytest.mark.parametrize(
    ("wrapper", "picked", "routed", "sent"),
    [
        ("copilot-native-ui", "m1", None, "m1"),
        ("copilot-native-ui", "m1", "m2", "m2"),
        ("copilot-native-ui", None, None, None),
        ("claude-code-native-ui", "m1", None, None),
    ],
)
def test_the_picked_model_goes_with_a_copilot_message(
    wrapper: str, picked: str | None, routed: str | None, sent: str | None
) -> None:
    conv = Conversation(
        id="a" * 32,
        created_at=0,
        updated_at=0,
        root_conversation_id="a" * 32,
        labels={"omnigent.wrapper": wrapper},
        model_override=picked,
    )
    body = SessionEventInput(
        type="message",
        data={"role": "user", "content": [{"type": "input_text", "text": "hi"}]},
    )
    event = _build_native_terminal_message_event(conv, body, model_override=routed)
    assert event.get("model_override") == sent


@pytest.mark.parametrize(
    ("harness", "shown"),
    [("copilot-native", None), ("native-copilot", None), ("claude-sdk", "agent-model")],
)
def test_a_copilot_terminal_is_not_shown_the_agents_own_model(
    harness: str, shown: str | None
) -> None:
    conv = Conversation(
        id="a" * 32,
        created_at=0,
        updated_at=0,
        root_conversation_id="a" * 32,
        model_override="picked-model",
        harness_override=harness,
    )
    spec = AgentSpec(
        spec_version=1,
        name="custom",
        executor=ExecutorSpec(type="omnigent", model="agent-model"),
    )
    model, _window = session_routes._session_model_and_context_window(conv, spec)
    assert model == shown


def test_the_server_marks_a_copilot_fork_to_carry_its_history() -> None:
    assert {"copilot-native", "native-copilot"} <= common._fork_history_harness_ids(
        ForkHistory.PREAMBLE
    )
    assert "copilot-native" in common._CURSOR_FORK_HISTORY_HARNESSES


@pytest.mark.parametrize(
    ("changed", "message"),
    [
        ({}, None),
        ({"external_session_id": bridge.copilot_session_id_for_conversation(SESSION)}, None),
        ({"terminal_launch_args": ["--allow-all"]}, "arguments changed"),
        ({"external_session_id": "11111111-2222-3333-4444-555555555555"}, "not its own"),
    ],
)
@pytest.mark.usefixtures("copilot")
async def test_a_launch_takes_only_checked_arguments_and_its_own_conversation(
    changed: dict[str, Any], message: str | None
) -> None:
    """Whoever may edit the session could change both while its connection was fetched."""
    checked = {"labels": {}, "terminal_launch_args": ["--no-color"]}
    answers = httpx.MockTransport(lambda _: httpx.Response(200, json={**checked, **changed}))
    async with httpx.AsyncClient(
        transport=answers, base_url="http://server.example.com"
    ) as client:
        token = current_launch.set(NativeLaunch(checked))
        try:
            with pytest.raises(OmnigentError, match=message) if message else nullcontext():
                await orchestration._pi_native_launch_config(
                    session_id=SESSION, server_client=client, harness="copilot-native"
                )
        finally:
            current_launch.reset(token)


async def test_another_harness_gets_its_launch_config_unchanged(copilot: _Copilot) -> None:
    config = SimpleNamespace(fork_carry_history=True, external_session_id=None)

    async def upstream(**_: Any) -> Any:
        return config

    wrapped = turns._launch_config(upstream, orchestration)
    assert await wrapped(session_id=SESSION, server_client=None, harness="cursor-native") is config
    assert not (copilot.bridge_dir / turns._LAUNCH_FILE).exists()
