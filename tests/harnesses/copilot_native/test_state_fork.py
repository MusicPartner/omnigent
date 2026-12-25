"""The native Copilot mirror over recordings of the real CLI: relaunch, withdrawal, turn ends.

The recordings in ``tests/fixtures/copilot_native`` come from Copilot CLI 1.0.129 against a mock
model, cut down to the fields the mirror reads.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from omnigent._fork.copilot_native_state import wrap_read_new_forward_events
from omnigent.harnesses.copilot_native import forwarder
from tests._helpers.polling import poll_until_async

_FIXTURES = Path(__file__).parents[2] / "fixtures" / "copilot_native"

_THREE_ROUNDS_TURN = "copilot:204a1a92-a4b0-4fc5-a0ee-6abf5c689dcd"
_FAILED_TURN = "copilot:0b58fe78-2809-45b5-a2ae-66991a4bc968"
_KILLED_TURN = "copilot:a5efd384-4e11-43d8-9180-13f933044a2a"


def _recording(name: str) -> list[bytes]:
    return (_FIXTURES / f"{name}.jsonl").read_bytes().splitlines(keepends=True)


def _summary(event: dict[str, Any]) -> tuple[str, ...]:
    """Name what one posted event tells the session."""
    data = event["data"]
    if event["type"] == "external_session_status":
        return data["status"], data["response_id"]
    if event["type"] == "external_session_usage":
        return "usage", str(data["cumulative_input_tokens"])
    if event["type"] == "external_compaction_status":
        return "compaction", data["status"]
    item = data["item_data"]
    if data["item_type"] == "message":
        return item["role"], item["content"][0]["text"]
    if data["item_type"] == "function_call":
        return "call", item["call_id"]
    return "output", item["call_id"], item["output"]


class _Mirror:
    """One session's forwarder, its recording file and the events the server accepted."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.events_file = tmp_path / "events.jsonl"
        self.bridge_dir = tmp_path / "bridge"
        self.posted: list[dict[str, Any]] = []
        self.refuse: Callable[[], bool] = lambda: False
        self._monkeypatch = monkeypatch

        def answer(request: httpx.Request) -> httpx.Response:
            if self.refuse():
                return httpx.Response(500)
            self.posted.append(json.loads(request.content))
            return httpx.Response(202, json={})

        monkeypatch.setattr(
            "omnigent.cli_auth.open_server_client",
            lambda base_url, **_: httpx.AsyncClient(
                base_url=base_url, transport=httpx.MockTransport(answer)
            ),
        )

    def restart_runner(self) -> None:
        """Drop what the reader keeps in memory."""
        self._monkeypatch.setattr(
            forwarder,
            "_read_new_forward_events",
            wrap_read_new_forward_events(
                forwarder._read_new_forward_events.__wrapped__,  # type: ignore[attr-defined]
                forwarder,
            ),
        )

    def launch(self, *contents: list[bytes]) -> list[tuple[str, ...]]:
        """Launch the terminal's mirror; return what it posts as the file takes each content."""
        forwarder.clear_copilot_bridge_state(self.bridge_dir)
        return asyncio.run(self._follow(contents))

    async def _follow(self, contents: tuple[list[bytes], ...]) -> list[tuple[str, ...]]:
        self.posted.clear()
        self._write(b"".join(contents[0]))
        task = asyncio.create_task(
            forwarder.forward_copilot_events_to_session(
                base_url="http://server",
                headers={},
                session_id="conv_1",
                bridge_dir=self.bridge_dir,
                agent_name="copilot",
                events_file=self.events_file,
                poll_interval_s=0.001,
            )
        )
        for content in contents:
            self._write(b"".join(content))
            await poll_until_async(self._has_read_all, interval_s=0.002)
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        return [_summary(event) for event in self.posted]

    def _write(self, content: bytes) -> None:
        """Append or cut the file, as Copilot does; anything else is a new recording."""
        old = self.events_file.read_bytes() if self.events_file.exists() else b""
        if content.startswith(old):
            with open(self.events_file, "ab") as log:
                log.write(content[len(old) :])
        elif old.startswith(content):
            os.truncate(self.events_file, len(content))
        else:
            self.events_file.write_bytes(content)

    def _has_read_all(self) -> bool:
        return forwarder._read_state(self.bridge_dir).offset == self.events_file.stat().st_size


@pytest.fixture
def mirror(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Mirror:
    return _Mirror(tmp_path, monkeypatch)


_POSTS = {
    # One turn with a start and an end record per model call.
    "three_tool_rounds": [
        ("user", "SCN-01 bitte arbeiten"),
        ("running", _THREE_ROUNDS_TURN),
        ("usage", "10"),
        ("call", "call_1"),
        ("output", "call_1", "tool-äöü\n<shellId: 0 completed with exit code 3>"),
        ("usage", "20"),
        ("call", "call_2"),
        (
            "output",
            "call_2",
            "Path C:\\work\\ws-b1\\fehlt.txt does not exist. Please provide a valid path.",
        ),
        ("usage", "30"),
        ("call", "call_3"),
        ("call", "call_4"),
        (
            "output",
            "call_4",
            "Tool 'no_such_tool' does not exist. Available tools that can be called are power",
        ),
        ("output", "call_3", "inhalt äöü\r\n"),
        ("usage", "1230"),
        ("assistant", "Fertig SCN-01 äöü"),
        ("idle", _THREE_ROUNDS_TURN),
    ],
    # The end record comes first and the error right behind it.
    "failed_turn": [
        ("user", "ERR-402 bitte"),
        ("running", _FAILED_TURN),
        ("failed", _FAILED_TURN),
    ],
    # Interrupted in the model call, then twice in a tool call: abort comes before or after
    # the end record, and the call gets no result record.
    "interrupts": [
        ("user", "KEY-04 los"),
        ("running", "copilot:a5cc8bb6-e204-4fd6-9457-16043b484ce6"),
        ("idle", "copilot:a5cc8bb6-e204-4fd6-9457-16043b484ce6"),
        ("user", "REW-02 los"),
        ("running", "copilot:8ac7b44a-39d9-463c-a366-3da489e553ad"),
        ("usage", "10"),
        ("call", "call_t"),
        ("output", "call_t", "Interrupted."),
        ("idle", "copilot:8ac7b44a-39d9-463c-a366-3da489e553ad"),
        ("user", "REW-03 los"),
        ("running", "copilot:31259af1-6162-4051-87ae-8914b735688f"),
        ("usage", "20"),
        ("call", "call_t"),
        ("output", "call_t", "Interrupted."),
        ("idle", "copilot:31259af1-6162-4051-87ae-8914b735688f"),
    ],
}


@pytest.mark.parametrize("record_by_record", [False, True])
@pytest.mark.parametrize("name", sorted(_POSTS))
def test_a_turn_runs_once_and_ends_once(
    mirror: _Mirror, name: str, record_by_record: bool
) -> None:
    records = _recording(name)
    contents = (
        [records[: count + 1] for count in range(len(records))] if record_by_record else [records]
    )

    assert mirror.launch(*contents) == _POSTS[name]


def test_sub_agents_leave_the_main_turn_alone(mirror: _Mirror) -> None:
    posts = mirror.launch(_recording("subagents"))

    first, second = (
        "copilot:0f87307c-e4c5-4843-8bd6-9983baa8bb91",
        "copilot:a685d223-",
    )
    states = [post for post in posts if post[0] in ("running", "idle", "failed")]
    assert states[:2] == [("running", first), ("idle", first)]
    assert [state for state, _ in states] == ["running", "idle"] * 3
    assert all(states[at][1] == states[at + 1][1] for at in (0, 2, 4))
    assert states[2][1].startswith(second)
    # The background agent's end starts the third turn without a user message.
    assert [text for role, text, *_ in posts if role == "user"] == ["TSK-01 los", "TSK-02 los"]
    assert [text for role, text, *_ in posts if role == "assistant"] == [
        "Haupt fertig TSK-01",
        "Haupt wartet TSK-02",
        "Haupt nach Hintergrund",
    ]
    calls = [call for kind, call, *_ in posts if kind == "call"]
    assert calls == ["call_task1", "call_task2", "1e4a1dd8-c276-4fd7-962d-706acbb38709"]


@pytest.mark.parametrize("runner_restarted", [False, True])
def test_a_relaunch_posts_only_what_is_new(mirror: _Mirror, runner_restarted: bool) -> None:
    old = _recording("three_tool_rounds")
    mirror.launch(old)
    if runner_restarted:
        mirror.restart_runner()

    assert mirror.launch(old) == []
    assert mirror.launch(old, old + _recording("failed_turn")) == _POSTS["failed_turn"]


def test_a_relaunch_of_a_long_chat_posts_nothing(mirror: _Mirror) -> None:
    """More records were posted than the state file keeps ids for."""
    count = forwarder._DEDUP_WINDOW + 100
    records = [
        json.dumps({"type": "user.message", "data": {"content": "hi"}, "id": f"id-{at}"}).encode()
        + b"\n"
        for at in range(count)
    ]
    forwarder._write_state(
        mirror.bridge_dir,
        forwarder._ForwardState(offset=1, seen_uuids=[f"id-{at}" for at in range(count)]),
    )

    assert mirror.launch(records) == []


@pytest.mark.parametrize("cut_to_nothing_first", [False, True])
def test_a_new_recording_is_read_from_the_start(
    mirror: _Mirror, cut_to_nothing_first: bool
) -> None:
    mirror.launch(_recording("three_tool_rounds"))
    new = _recording("failed_turn")

    if cut_to_nothing_first:
        posts = mirror.launch([], new)
    else:
        mirror.events_file.unlink()
        posts = mirror.launch(new)

    assert posts == _POSTS["failed_turn"]


@pytest.mark.parametrize("runner_restarted", [False, True])
def test_a_withdrawn_turn_ends_and_nothing_is_posted_again(
    mirror: _Mirror, runner_restarted: bool
) -> None:
    """Esc Esc before the answer takes the turn's records out of the file."""
    old = _recording("three_tool_rounds")
    if runner_restarted:
        mirror.launch(old)
        mirror.restart_runner()
    withdrawn = _recording("killed_in_tool_call")[:2]

    posts = mirror.launch(old, old + withdrawn, old, old + _recording("failed_turn"))

    assert posts == [
        *([] if runner_restarted else _POSTS["three_tool_rounds"]),
        ("user", "KIL-01 los"),
        ("running", _KILLED_TURN),
        ("idle", _KILLED_TURN),
        *_POSTS["failed_turn"],
    ]


def test_a_resume_closes_the_tool_call_the_kill_left_open(mirror: _Mirror) -> None:
    """The runner has reported the stop, so the resume itself posts no state."""
    killed = _recording("killed_in_tool_call")
    assert mirror.launch(killed)[-1] == ("call", "call_k")
    resume = _recording("resume")[7:]

    assert mirror.launch(killed, killed + resume) == [
        ("output", "call_k", "Interrupted."),
        ("user", "WID-02 los"),
        ("running", "copilot:f44ff857-8f16-400c-9c4b-8c86e3f03c01"),
        ("usage", "20"),
        ("assistant", "zweite"),
        ("idle", "copilot:f44ff857-8f16-400c-9c4b-8c86e3f03c01"),
    ]


def test_a_refused_post_is_sent_again_without_loss_or_repeat(mirror: _Mirror) -> None:
    attempts = iter(range(1000))
    mirror.refuse = lambda: next(attempts) % 2 == 0

    assert mirror.launch(_recording("interrupts")) == _POSTS["interrupts"]
