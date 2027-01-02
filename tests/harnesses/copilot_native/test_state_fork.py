"""The native Copilot mirror over recordings of the real CLI: relaunch, withdrawal, turn ends.

The recordings in ``tests/fixtures/copilot_native`` come from Copilot CLI 1.0.129 against a mock
model, cut down to the fields the mirror reads. ``_turn`` builds the shapes no recording has.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import tracemalloc
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from omnigent._fork import copilot_modes, copilot_native_state
from omnigent._fork.copilot_native_state import (
    _lines,
    _posted_before,
    wrap_read_new_forward_events,
)
from omnigent._fork.copilot_native_subagents import _Subagents
from omnigent.harnesses.copilot_native import forwarder
from omnigent.inner.executor import TextChunk, ToolCallRequest, TurnComplete
from omnigent.server.routes._sessions.helpers import _EXTERNAL_RESPONSE_ID_MAX_LEN
from tests._helpers.polling import poll_until_async

_FIXTURES = Path(__file__).parents[2] / "fixtures" / "copilot_native"

# Gives the recordings' call ids the length of real ones; the expectations leave it out.
_CALL_ID_REST = "AbCdEfGhIjKlMnOpQrStUvWxYz0"

_THREE_ROUNDS_TURN = "copilot:204a1a92-a4b0-4fc5-a0ee-6abf5c689dcd"
_FAILED_TURN = "copilot:0b58fe78-2809-45b5-a2ae-66991a4bc968"
_KILLED_TURN = "copilot:a5efd384-4e11-43d8-9180-13f933044a2a"


def _recording(name: str) -> list[bytes]:
    return (_FIXTURES / f"{name}.jsonl").read_bytes().splitlines(keepends=True)


def _turn(name: str, *records: tuple[str, dict[str, Any]]) -> list[bytes]:
    """Return one turn's recording: a user message, the first turn start, then *records*."""
    shapes = [("user.message", {"content": name}), ("assistant.turn_start", {}), *records]
    return [
        json.dumps({"type": kind, "data": data, "id": f"{name}-{at}"}).encode() + b"\n"
        for at, (kind, data) in enumerate(shapes)
    ]


def _says(text: str, *tools: str) -> tuple[str, dict[str, Any]]:
    requests = [{"toolCallId": tool, "name": tool} for tool in tools]
    return "assistant.message", {"content": text, "toolRequests": requests}


def _runs(tool: str) -> list[tuple[str, dict[str, Any]]]:
    return [
        ("tool.execution_start", {"toolCallId": tool, "toolName": tool}),
        ("tool.execution_complete", {"toolCallId": tool, "result": {"content": "done"}}),
    ]


_TURN_START: tuple[str, dict[str, Any]] = ("assistant.turn_start", {})
_TURN_END: tuple[str, dict[str, Any]] = ("assistant.turn_end", {})


def _server_refuses(event: dict[str, Any]) -> bool:
    """Whether the server answers 400 because the item's response id is too long."""
    response_id = event["data"].get("response_id") or ""
    is_item = event["type"] == "external_conversation_item"
    return is_item and len(response_id) > _EXTERNAL_RESPONSE_ID_MAX_LEN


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
    call_id = item["call_id"].removesuffix(_CALL_ID_REST)
    if data["item_type"] == "function_call":
        return "call", call_id
    return "output", call_id, item["output"]


class _Mirror:
    """One session's forwarder, its recording file and the events the server accepted."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.events_file = tmp_path / "events.jsonl"
        self.bridge_dir = tmp_path / "bridge"
        self.posted: list[dict[str, Any]] = []
        self.refuse: Callable[[], bool] = lambda: False
        self._monkeypatch = monkeypatch

        def answer(request: httpx.Request) -> httpx.Response:
            event = json.loads(request.content)
            if event["type"] == "external_permission_mode_change":
                return httpx.Response(202, json={})  # see test_fork_copilot_native_report.py
            if self.refuse():
                return httpx.Response(500)
            if _server_refuses(event):
                return httpx.Response(400)
            self.posted.append(event)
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

    def lose_folder(self) -> None:
        """Do what the runner does on archive, or when a side chat is stopped."""
        shutil.rmtree(self.bridge_dir)

    def launch(self, *contents: list[bytes]) -> list[tuple[str, ...]]:
        """Launch the terminal's mirror; return what it posts as the file takes each content."""
        forwarder.clear_copilot_bridge_state(self.bridge_dir)
        return self.follow(*contents)

    def follow(self, *contents: list[bytes]) -> list[tuple[str, ...]]:
        """Run the mirror as :meth:`launch` does, or start it again within a launch."""
        return asyncio.run(self._follow(contents))

    async def _follow(self, contents: tuple[list[bytes], ...]) -> list[tuple[str, ...]]:
        self.posted.clear()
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
        # Copilot takes seconds to its first message, so the mirror has started by then.
        await poll_until_async((self.bridge_dir / forwarder._STATE_FILE).exists, interval_s=0.002)
        for content in contents:
            self._write(b"".join(content))
            await poll_until_async(self._has_read_all, timeout_s=60.0, interval_s=0.002)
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


@pytest.mark.parametrize("runner_restarted", [False, True])
def test_a_relaunch_after_the_folder_was_lost_posts_only_what_is_new(
    mirror: _Mirror, runner_restarted: bool
) -> None:
    old = _recording("three_tool_rounds")
    mirror.launch(old)
    mirror.lose_folder()
    if runner_restarted:
        mirror.restart_runner()
    withdrawn = _recording("killed_in_tool_call")[:2]
    answered = old + _recording("resume")[7:]

    # Esc Esc takes out all the records this launch has posted.
    assert mirror.launch(old, old + withdrawn, old, answered) == [
        ("user", "KIL-01 los"),
        ("running", _KILLED_TURN),
        ("idle", _KILLED_TURN),
        ("user", "WID-02 los"),
        ("running", "copilot:f44ff857-8f16-400c-9c4b-8c86e3f03c01"),
        # The totals go on from the 1230 of the old recording.
        ("usage", "1240"),
        ("assistant", "zweite"),
        ("idle", "copilot:f44ff857-8f16-400c-9c4b-8c86e3f03c01"),
    ]
    assert mirror.launch(answered) == []


@pytest.mark.parametrize("restarted", ["mirror", "runner"])
def test_a_chat_nothing_was_posted_of_is_read_from_the_start(
    mirror: _Mirror, restarted: str
) -> None:
    assert mirror.launch() == []
    if restarted == "runner":
        # No message was written yet, so there still is no recording.
        mirror.restart_runner()
        posts = mirror.launch(_recording("failed_turn"))
    else:
        # The mirror crashed, and the first message was written before it was back.
        mirror.events_file.write_bytes(b"".join(_recording("failed_turn")))
        posts = mirror.follow(_recording("failed_turn"))

    assert posts == _POSTS["failed_turn"]


def test_a_relaunch_that_cannot_write_the_position_keeps_it(
    mirror: _Mirror, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = _recording("three_tool_rounds")
    mirror.launch(old)

    def refuse(*_: object) -> None:
        raise PermissionError

    with monkeypatch.context() as patch:
        patch.setattr(forwarder.os, "replace", refuse)
        forwarder.clear_copilot_bridge_state(mirror.bridge_dir)

    assert mirror.follow(old) == []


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


_MAIN = b'{"id": "a", "data": "' + b"x" * 300 + b'"}\n'
_SUB = b'{"id": "b", "agentId": "s"}\n'


@pytest.mark.parametrize(
    ("content", "start", "stop", "ids"),
    [
        pytest.param(b"", 0, None, [], id="empty"),
        pytest.param(_MAIN + _SUB[:-1], 0, None, ["a"], id="half-written"),
        pytest.param(_MAIN + b"junk\n" + _SUB, 0, None, ["a", None, "b"], id="no-record"),
        pytest.param(_MAIN + _SUB, len(_MAIN), None, ["b"], id="from-a-position"),
        pytest.param(_MAIN + _SUB, 0, len(_MAIN), ["a"], id="up-to-a-position"),
        pytest.param(_SUB, len(_MAIN), None, [], id="shrunk"),
    ],
)
def test_a_recording_is_read_line_by_line(
    tmp_path: Path, content: bytes, start: int, stop: int | None, ids: list[str | None]
) -> None:
    events_file = tmp_path / "events.jsonl"
    events_file.write_bytes(content)

    lines = list(_lines(events_file, start, stop=stop, sub_agents=True))

    assert [record and record["id"] for _, _, record in lines] == ids
    assert [tail for _, tail, _ in lines] == [content[start:end][-256:] for end, _, _ in lines]


def test_a_launch_does_not_load_the_recording(tmp_path: Path) -> None:
    events_file = tmp_path / "events.jsonl"
    record = {"type": "tool.execution_complete", "id": "a", "data": {"result": "x" * 10_000}}
    events_file.write_bytes((json.dumps(record).encode() + b"\n") * 500)
    subagents = _Subagents(
        forwarder,
        session_id="conv_1",
        bridge_dir=tmp_path / "bridge",
        agent_name="copilot",
        events_file=events_file,
    )

    tracemalloc.start()
    try:
        _posted_before(forwarder, events_file)
        # A reader that knows the posted ids only, as after a restart of the runner.
        _, end, _ = forwarder._read_new_forward_events(events_file, 0, {"a"}, "copilot", "")
        asyncio.run(subagents.collect())
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert end == events_file.stat().st_size
    assert peak < end / 5


@pytest.mark.parametrize(
    ("changes", "removed", "written"),
    [
        pytest.param({}, False, False, id="unchanged"),
        pytest.param({}, True, True, id="file-missing"),
        pytest.param({"offset": 8}, False, True, id="moved"),
        pytest.param({"input_tokens": 1}, False, True, id="counted"),
    ],
)
def test_the_position_file_is_written_only_to_change_it(
    tmp_path: Path, changes: dict[str, int], removed: bool, written: bool
) -> None:
    # More ids than the file keeps, as a long chat holds them in memory.
    ids = [f"id-{at}" for at in range(forwarder._DEDUP_WINDOW + 1)]
    state = forwarder._ForwardState(offset=7, seen_uuids=ids)
    path = tmp_path / forwarder._STATE_FILE
    assert forwarder._write_state(tmp_path, state)
    os.utime(path, (0, 0))
    if removed:
        path.unlink()

    assert forwarder._write_state(tmp_path, replace(state, **changes))

    assert (path.stat().st_mtime != 0) is written
    assert forwarder._read_state(tmp_path) == replace(state, seen_uuids=ids[1:], **changes)


def test_tool_results_carry_their_calls_response_id(mirror: _Mirror) -> None:
    """Every mirrored tool output shares its function_call's response_id (main and interrupted)."""
    records = _turn(
        "pair",
        _says("", "c1", "c2"),
        *_runs("c1"),
        ("tool.execution_start", {"toolCallId": "c2", "toolName": "view"}),
        ("abort", {"reason": "user_initiated"}),
    )
    mirror.launch(records)

    calls = {
        e["data"]["item_data"]["call_id"]: e["data"]["response_id"]
        for e in mirror.posted
        if e["type"] == "external_conversation_item" and e["data"]["item_type"] == "function_call"
    }
    outputs = {
        e["data"]["item_data"]["call_id"]: e["data"]["response_id"]
        for e in mirror.posted
        if e["type"] == "external_conversation_item"
        and e["data"]["item_type"] == "function_call_output"
    }
    assert set(calls) == {"c1", "c2"}
    assert outputs == calls


def test_an_empty_position_is_written_where_there_is_no_file(tmp_path: Path) -> None:
    assert forwarder._write_state(tmp_path, forwarder._ForwardState(seen_uuids=[]))

    assert (tmp_path / forwarder._STATE_FILE).exists()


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


_SHAPES = {
    "autopilot": (
        [
            _says("", "task_complete"),
            *_runs("task_complete"),
            ("session.task_complete", {"summary": "done", "success": True}),
            _TURN_END,
        ],
        [
            ("call", "task_complete"),
            ("output", "task_complete", "done"),
            ("assistant", "done"),
            "idle",
        ],
    ),
    # Copilot goes on by itself after its answer, so the summary would be a second one.
    "autopilot after an answer": (
        [
            _says("here it is"),
            _TURN_END,
            # Autopilot's continuation is a user message of its own, not the person's.
            ("user.message", {"content": "", "source": "autopilot"}),
            _TURN_START,
            _says("", "task_complete"),
            *_runs("task_complete"),
            ("session.task_complete", {"summary": "done", "success": True}),
            _TURN_END,
        ],
        [
            ("assistant", "here it is"),
            "idle",
            ("running", "copilot:go-5"),
            ("call", "task_complete"),
            ("output", "task_complete", "done"),
            ("idle", "copilot:go-5"),
        ],
    ),
    "one answer in several messages": (
        [
            _says("I look", "view"),
            _says("and think"),
            *_runs("view"),
            _TURN_END,
            _TURN_START,
            _says("first"),
            _says("second"),
            _TURN_END,
        ],
        [
            ("assistant", "I look"),
            ("assistant", "and think"),
            ("call", "view"),
            ("output", "view", "done"),
            ("assistant", "first"),
            ("assistant", "second"),
            "idle",
        ],
    ),
    "empty answer that failed": (
        [_says(""), _TURN_END, ("session.error", {"message": "no answer"})],
        ["failed"],
    ),
    "empty answer after a tool": (
        [_says("", "view"), *_runs("view"), _TURN_END, _TURN_START, _says(""), _TURN_END],
        [("call", "view"), ("output", "view", "done"), "idle"],
    ),
}


@pytest.mark.parametrize("shape", sorted(_SHAPES))
def test_a_turn_ends_with_its_last_answer(mirror: _Mirror, shape: str) -> None:
    records, expected = _SHAPES[shape]

    posts = mirror.launch(_turn("go", *records))

    assert posts[:2] == [("user", "go"), ("running", "copilot:go-1")]
    assert posts[2:] == [
        (post, "copilot:go-1") if isinstance(post, str) else post for post in expected
    ]


_RELOAD = "Folder trusted for this session, but plugin reload failed: inputs changed"


def test_a_turn_ends_when_only_the_plugins_could_not_be_loaded_again(mirror: _Mirror) -> None:
    error = ("session.error", {"errorType": "folder_trust", "message": _RELOAD})
    posts = mirror.launch(_turn("go", _says("done"), _TURN_END, error))
    assert [post[0] for post in posts] == ["user", "running", "assistant", "idle"]


@pytest.mark.parametrize(
    ("kind", "message", "status"),
    [
        ("folder_trust", _RELOAD, []),
        ("folder_trust", "This folder is not trusted. Please confirm folder trust.", ["failed"]),
        ("quota", _RELOAD, ["failed"]),
    ],
)
def test_an_error_of_the_trust_question_does_not_fail_a_new_chat(
    mirror: _Mirror, kind: str, message: str, status: list[str]
) -> None:
    error = {"type": "session.error", "id": "e", "data": {"errorType": kind, "message": message}}
    failed = [json.dumps(error).encode() + b"\n"]

    posts = mirror.launch(failed)
    assert [post[0] for post in posts] == status

    posts = mirror.launch(failed + _turn("go", _says("done"), _TURN_END))
    assert [post[0] for post in posts] == ["user", "running", "assistant", "idle"]


def test_thinking_comes_before_its_answer_and_the_cost_at_the_end(
    mirror: _Mirror, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(f"{__name__}._summary", lambda event: event["data"])
    _, answer = _says("done")
    thinks = ("assistant.message", {**answer, "reasoningText": "Let me see"})
    cost = ("session.usage_checkpoint", {"totalNanoAiu": 1_900_000_000})
    recording = _turn("go", thinks, _TURN_END, ("session.usage_checkpoint", {}), cost)

    _, running, thought, said, idle, spent = mirror.launch(recording)

    assert (running["status"], idle["status"]) == ("running", "idle")
    assert thought["item_type"] == "reasoning"
    assert thought["item_data"]["content"] == [{"type": "reasoning_text", "text": "Let me see"}]
    assert said["item_type"] == "message"
    assert spent == {"cumulative_cost_usd": pytest.approx(0.019), "cost_covers_subagents": True}
    mirror.restart_runner()
    assert mirror.launch(recording) == []


@pytest.mark.parametrize(
    ("wrote", "summary", "added"),
    [
        ("", "done", "done"),
        # The written answer stands; its summary is not posted after it.
        ("first", "done", None),
        ("", "", None),
    ],
)
async def test_a_turn_without_a_terminal_keeps_a_summary_that_is_its_only_answer(
    wrote: str, summary: str, added: str | None
) -> None:
    call = ToolCallRequest(name="task_complete", args={"summary": summary})
    turn = [TextChunk(text=wrote)] if wrote else []
    turn += [call, TurnComplete(response=wrote or None)]

    async def run(self: object, messages: list[Any]) -> Any:
        for event in turn:
            yield event

    sdk = SimpleNamespace(execution=None, permission_mode="")
    executor: Any = SimpleNamespace(_github_token=None, _managed_provider=None, _sdk=sdk)
    shown = [event async for event in copilot_modes.wrap_run_turn(run)(executor, [])]

    assert shown == (
        [*turn[:-1], TextChunk(text=added), TurnComplete(response=added)] if added else turn
    )


def test_an_equally_long_new_message_survives_a_refused_post(tmp_path: Path) -> None:
    """The reader is asked again from the same offset until its posts are accepted."""
    read = forwarder._read_new_forward_events
    events_file = tmp_path / "events.jsonl"
    old = _turn("aa")
    events_file.write_bytes(b"".join(old))
    posted, offset, text = read(events_file, 0, set(), "copilot", "")
    seen = {action.uuid for action in posted}
    events_file.write_bytes(b"".join(_turn("bb")))

    refused = read(events_file, offset, seen, "copilot", text)
    again = read(events_file, offset, seen, "copilot", text)

    assert refused[1] == offset
    assert [action.uuid for action in again[0]] == ["copilot:aa-1:withdrawn", "bb-0", "bb-1"]
    assert again == refused


def test_a_marked_message_is_mirrored_as_it_was_sent(mirror: _Mirror) -> None:
    assert mirror.launch(_turn("\u200b \n!whoami"))[0] == ("user", "!whoami")


def test_a_recording_cut_during_a_full_read_loses_no_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    events_file = tmp_path / "events.jsonl"
    kept, withdrawn, new = _turn("kept"), _turn("withdrawn"), _turn("new")
    events_file.write_bytes(b"".join(kept + withdrawn))
    seen = {f"{name}-{at}" for name in ("kept", "withdrawn") for at in range(2)}
    lines, passes = copilot_native_state._lines, iter(range(1000))

    def cut_before_the_second_pass(*args: Any, **options: Any) -> Any:
        if next(passes) == 1:
            events_file.write_bytes(b"".join(kept + new))
        return lines(*args, **options)

    monkeypatch.setattr(copilot_native_state, "_lines", cut_before_the_second_pass)
    read, offset, text, posted = forwarder._read_new_forward_events, 0, "", []
    for _ in range(3):
        actions, offset, text = read(events_file, offset, seen, "copilot", text)
        posted += [action.uuid for action in actions]
        seen |= {action.uuid for action in actions}
    assert "new-0" in posted


def test_a_message_written_during_the_first_read_is_not_taken_as_posted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    events_file = tmp_path / "events.jsonl"
    events_file.write_bytes(b"".join(_turn("old")))
    usage = forwarder._event_to_usage

    def write_and_read(record: dict[str, Any]) -> Any:
        with open(events_file, "ab") as log:
            log.write(b"".join(_turn("new")))
        monkeypatch.setattr(forwarder, "_event_to_usage", usage)
        return usage(record)

    monkeypatch.setattr(forwarder, "_event_to_usage", write_and_read)
    state = copilot_native_state._posted_before(forwarder, events_file)
    assert state.seen_uuids == ["old-0", "old-1"]
