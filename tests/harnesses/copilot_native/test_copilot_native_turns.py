"""A changed model and a fork's history on their way to native Copilot, and back to the web.

The executor, the launch config, the mirror and the server's event builder are real; the
terminal is :class:`_Copilot`, which records what Copilot CLI 1.0.129 was seen to record.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from omnigent._fork import copilot_native_turns as turns
from omnigent.entities.conversation import Conversation
from omnigent.harness_capabilities import ForkHistory
from omnigent.harnesses.copilot_native import bridge, forwarder
from omnigent.inner import copilot_native_executor as cne
from omnigent.inner.executor import ExecutorConfig, ExecutorError, TurnComplete
from omnigent.runner.native import orchestration
from omnigent.server.routes._sessions import common
from omnigent.server.routes._sessions.orchestration import _build_native_terminal_message_event
from omnigent.server.schemas import SessionEventInput
from omnigent.stores.conversation_store import FORK_CARRY_HISTORY_LABEL_KEY

SESSION = "conv_copilot"
_BUSY = " ● Working · 111 B          ctrl+c interrupt\n❯ \n Interactive · Manual Approval"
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
        self.busy_polls = 0
        self.fails = False
        self._queued: list[str] = []
        self.executor = cne.CopilotNativeExecutor(bridge_dir=self.bridge_dir)

    def record(self, kind: str, **data: Any) -> None:
        self.events_file.parent.mkdir(parents=True, exist_ok=True)
        with open(self.events_file, "a", encoding="utf-8") as log:
            log.write(json.dumps({"type": kind, "data": data, "id": "r"}) + "\n")

    def inject(self, bridge_dir: Path, *, content: str) -> None:
        assert bridge_dir == self.bridge_dir
        if self.fails:
            raise RuntimeError("the terminal is gone")
        self.sent.append(content)
        if not content.startswith("/model "):
            self.record("user.message", content=content)
        elif self.busy_polls:
            self._queued.append(content)
        else:
            self._switch(content)

    def _switch(self, command: str) -> None:
        model = command.removeprefix("/model ")
        if model != "unknown":
            self.record("session.model_change", newModel=model, source="model_command")

    def pane(self, bridge_dir: Path) -> str:
        if self.busy_polls:
            self.busy_polls -= 1
            return _BUSY
        while self._queued:
            self._switch(self._queued.pop())
        return "❯ \n Interactive · Manual Approval · / commands"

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


async def _launch(
    model: str | None = None, *, fork: bool = False, items: list[Any] | None = None
) -> None:
    """Read the launch config as a (re)launch does; ``items=None`` makes the history unreadable."""

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/items"):
            return httpx.Response(
                200 if items is not None else 500, json={"data": items, "has_more": False}
            )
        labels = {FORK_CARRY_HISTORY_LABEL_KEY: "1"} if fork else {}
        return httpx.Response(200, json={"labels": labels, "model_override": model})

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(answer), base_url="http://server.example.com"
    ) as client:
        await orchestration._pi_native_launch_config(
            session_id=SESSION, server_client=client, harness="copilot-native"
        )


@pytest.mark.parametrize(
    ("launched", "in_terminal", "picked", "sent"),
    [
        pytest.param(None, None, None, ["hi"], id="no-pick"),
        pytest.param("m1", None, "m1", ["hi"], id="unchanged"),
        pytest.param("m1", None, "m2", ["/model m2", "hi"], id="changed"),
        pytest.param(None, None, "m2", ["/model m2", "hi"], id="first-pick"),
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
    await _launch(launched)
    if in_terminal:
        copilot.record("session.model_change", newModel=in_terminal, providerId="own")
    assert isinstance(await copilot.say("hi", picked), TurnComplete)
    assert isinstance(await copilot.say("again", picked), TurnComplete)
    assert copilot.sent == [*sent, "again"]


async def test_an_unconfirmed_change_holds_the_message_back_and_the_next_one_goes_through(
    copilot: _Copilot,
) -> None:
    await _launch("m1")
    refused = await copilot.say("hi", "unknown")
    assert isinstance(refused, ExecutorError)
    assert "did not confirm the change to unknown" in refused.message
    # The server keeps an undelivered message in the chat, and the executor lives on.
    assert (refused.undelivered, refused.preserve_session) == (True, True)
    assert copilot.sent == ["/model unknown"]

    assert isinstance(await copilot.say("hi", "unknown"), TurnComplete)
    assert copilot.sent == ["/model unknown", "hi"]


async def test_a_change_that_never_reached_the_terminal_is_sent_again(copilot: _Copilot) -> None:
    await _launch("m1")
    copilot.fails = True
    failed = await copilot.say("hi", "m2")
    assert isinstance(failed, ExecutorError)
    assert failed.undelivered and "the terminal is gone" in failed.message
    copilot.fails = False
    await copilot.say("hi", "m2")
    assert copilot.sent == ["/model m2", "hi"]


async def test_during_a_turn_the_message_waits_for_the_change_and_keeps_its_place(
    copilot: _Copilot, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The turn outlasts the time an idle Copilot gets to confirm.
    monkeypatch.setattr(turns, "_POLL_S", 0.01)
    await _launch("m1")
    copilot.busy_polls = 30
    first = asyncio.create_task(copilot.say("first", "m2"))
    while not copilot.sent:
        await asyncio.sleep(0.001)
    assert await copilot.executor.enqueue_session_message("main", "second")
    assert isinstance(await first, TurnComplete)
    assert copilot.sent == ["/model m2", "first", "second"]


async def test_a_turn_that_does_not_end_does_not_hold_the_message_forever(
    copilot: _Copilot, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(turns, "_HOLD_S", 0.05)
    await _launch("m1")
    copilot.busy_polls = 1_000_000
    assert isinstance(await copilot.say("hi", "m2"), ExecutorError)
    assert copilot.sent == ["/model m2"]


def _mirrored(content: str) -> str:
    event = {"type": "user.message", "id": "u1", "data": {"content": content}}
    item = forwarder._event_to_item(event, "copilot")
    assert item is not None
    return item.item_data["content"][0]["text"]


async def test_a_fork_tells_its_history_once_and_the_web_shows_only_the_message(
    copilot: _Copilot,
) -> None:
    await _launch(fork=True, items=_EARLIER)
    copilot.fails = True
    assert isinstance(await copilot.say("Go on."), ExecutorError)
    copilot.fails = False
    await copilot.say("Go on.")
    await copilot.say("And then?")
    await _launch(fork=True, items=_EARLIER)
    await copilot.say("Back again.")

    first, *later = copilot.sent
    assert "You: Plan A?\n\nAssistant: Yes." in first
    assert first.endswith("\n\nGo on.")
    assert later == ["And then?", "Back again."]
    assert _mirrored(first) == "Go on."


@pytest.mark.parametrize(
    ("fork", "items"),
    [(False, _EARLIER), (True, []), (True, None)],
    ids=["no-fork", "empty-history", "unreadable-history"],
)
async def test_without_a_history_the_message_goes_as_it_was_written(
    fork: bool, items: list[Any] | None, copilot: _Copilot
) -> None:
    await _launch(fork=fork, items=items)
    await copilot.say("hi")
    assert copilot.sent == ["hi"]


async def test_a_fork_with_another_model_switches_before_its_history(copilot: _Copilot) -> None:
    await _launch("m1", fork=True, items=_EARLIER)
    await copilot.say("Go on.", "m2")
    command, message = copilot.sent
    assert command == "/model m2"
    assert "Plan A?" in message


def test_a_long_history_keeps_its_newest_part_within_copilots_limit() -> None:
    history = "You: oldest\n\n" + "ä€" * 10_000 + "\n\nAssistant: newest"
    message = turns._with_history(history, "Go on.")
    assert message is not None
    size = len(message.encode())
    # A cut inside a character drops at most the rest of it.
    assert turns._MAX_MESSAGE_BYTES - 3 <= size <= turns._MAX_MESSAGE_BYTES
    assert "oldest" not in message
    assert turns._LEFT_OUT in message
    assert "Assistant: newest" in message
    assert _mirrored(message) == "Go on."


async def test_a_first_message_that_leaves_no_room_goes_alone_and_the_history_follows(
    copilot: _Copilot,
) -> None:
    long_history = [{**_EARLIER[0], "content": "x" * 5_000}]
    await _launch(fork=True, items=long_history)
    long_text = "y" * (turns._MAX_MESSAGE_BYTES - 500)
    await copilot.say(long_text)
    await copilot.say("Go on.")
    assert copilot.sent[0] == long_text
    assert "x" * 5_000 in copilot.sent[1]


def test_a_message_about_the_history_tag_is_mirrored_as_written() -> None:
    text = "What does <omnigent_fork_history> mean?"
    assert _mirrored(text) == text


async def test_the_web_shows_the_model_that_answered(copilot: _Copilot) -> None:
    posts: list[tuple[str, str]] = []
    refusals = iter([True])

    def answer(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if body["type"] == "external_model_change" and next(refusals, False):
            return httpx.Response(500)
        posts.append((body["type"], body["data"]["model"]))
        return httpx.Response(202, json={})

    await _launch("m1")
    state = forwarder._ForwardState(seen_uuids=[])
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(answer), base_url="http://server.example.com"
    ) as client:
        for model in ("m1", "m1", "m2"):
            usage = forwarder._UsageRecord("u", 1, 1, 0, 0, model)
            await forwarder._post_external_session_usage(
                client, session_id=SESSION, state=state, usage=usage
            )
    assert [post for post in posts if post[0] == "external_model_change"] == [
        ("external_model_change", "m1"),
        ("external_model_change", "m2"),
    ]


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


def test_the_server_marks_a_copilot_fork_to_carry_its_history() -> None:
    assert {"copilot-native", "native-copilot"} <= common._fork_history_harness_ids(
        ForkHistory.PREAMBLE
    )
    assert "copilot-native" in common._CURSOR_FORK_HISTORY_HARNESSES


async def test_another_harness_gets_its_launch_config_unchanged(copilot: _Copilot) -> None:
    config = SimpleNamespace(fork_carry_history=True, external_session_id=None)

    async def upstream(**_: Any) -> Any:
        return config

    wrapped = turns._launch_config(upstream, orchestration)
    assert await wrapped(session_id=SESSION, server_client=None, harness="cursor-native") is config
    assert not (copilot.bridge_dir / turns._LAUNCH_FILE).exists()
