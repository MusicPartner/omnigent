"""The status of a native Copilot session, over everything that reports it.

The mirror follows Copilot's log, the end of a message's delivery says idle, and the watcher of
the terminal says running and idle with the screen. The first two tests hold the recorded order
of events of Copilot CLI 1.0.129 on Windows.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import json
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from omnigent.harnesses.copilot_native import bridge, forwarder
from omnigent.runner import app as runner_app
from omnigent.runner.resource_registry import (
    COPILOT_NATIVE_TERMINAL_ROLE,
    SessionResourceRegistry,
)
from omnigent.terminals.registry import TerminalRegistry
from tests._helpers.polling import poll_until_async

_SESSION = "conv_status"
_EDGES = f"╻{'▄' * 40}\n┃\n╹{'▀' * 40}\n"
_RESTS = f"{_EDGES} Interactive · / commands   gpt-4.1\n"
_WORKS = f"{_EDGES} Working · ctrl+c interrupt   gpt-4.1\n"
_ASKS = f"╭{'─' * 40}╮\n│ Run it?\n│ ❯ 1. Yes\n│ esc to cancel\n╰{'─' * 40}╯\n"
_LOW = _EDGES

_Record = tuple[str, dict[str, Any]]
_START: _Record = ("assistant.turn_start", {})
_CALLS: list[_Record] = [
    ("assistant.message", {"content": "", "toolRequests": [{"toolCallId": "c1", "name": "x"}]}),
    ("tool.execution_start", {"toolCallId": "c1", "toolName": "x"}),
]
_ANSWERS: list[_Record] = [
    ("assistant.message", {"content": "Done", "toolRequests": []}),
    ("assistant.turn_end", {}),
]
_FAILS: list[_Record] = [
    ("assistant.turn_end", {}),
    ("session.error", {"message": "Model example-1 not found on provider"}),
]


class _Session:
    """A session's runner, its Copilot, and what the server hears of its status."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.folder = tmp_path / "bridge"
        self.log = tmp_path / "events.jsonl"
        self.screen = _RESTS
        self.registry = SessionResourceRegistry(terminal_registry=TerminalRegistry())
        self.role(COPILOT_NATIVE_TERMINAL_ROLE)
        #: Each status with its response id, the runner's own without one.
        self.heard: list[tuple[str, str | None]] = []
        self._written = 0
        self._queue: asyncio.Queue[Any] = asyncio.Queue()
        self._task: asyncio.Task[None] | None = None

        def answer(request: httpx.Request) -> httpx.Response:
            event = json.loads(request.content)
            if event["type"] == "external_session_status":
                data = event["data"]
                self.heard.append((data["status"], data["response_id"]))
                self.registry.note_external_session_status(_SESSION, data["status"])
            return httpx.Response(202, json={})

        monkeypatch.setattr(
            "omnigent.cli_auth.open_server_client",
            lambda base_url, **_: httpx.AsyncClient(
                base_url=base_url, transport=httpx.MockTransport(answer)
            ),
        )
        monkeypatch.setattr(bridge, "capture_copilot_pane", lambda _dir: self.screen)

    def role(self, role: str) -> None:
        self.registry._terminal_roles[(_SESSION, "terminal_copilot_main")] = role

    async def launch(self) -> None:
        self._task = asyncio.create_task(
            forwarder.forward_copilot_events_to_session(
                base_url="http://server",
                headers={},
                session_id=_SESSION,
                bridge_dir=self.folder,
                agent_name="copilot",
                events_file=self.log,
                poll_interval_s=0.001,
            )
        )
        await poll_until_async((self.folder / forwarder._STATE_FILE).exists, interval_s=0.002)

    async def end_mirror(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    async def writes(self, *records: _Record) -> None:
        """Let Copilot write *records*, and wait until the mirror has them."""
        with self.log.open("ab") as log:
            for kind, data in records:
                self._written += 1
                record = {"id": f"r{self._written}", "type": kind, "data": data}
                log.write(json.dumps(record).encode() + b"\n")
        size = self.log.stat().st_size
        await poll_until_async(
            lambda: forwarder._read_state(self.folder).offset == size, interval_s=0.002
        )

    def _publish(self, status: str) -> str:
        """Report *status* as the runner does; return what the runner notes for itself."""
        event = {"type": "session.status", "status": status}
        runner_app.bounded_put(
            self._queue, event, cap=100, what="event queue", session_id=_SESSION
        )
        while not self._queue.empty():
            self.heard.append((self._queue.get_nowait()["status"], None))
        return event["status"]

    def message(self) -> None:
        self.registry.wake_session_terminal_watchers(_SESSION)
        self._publish("running")

    def delivered(self, status: str = "idle") -> str:
        return self._publish(status)

    def pane(self, *edges: str) -> None:
        """Let the watcher of the terminal report *edges*."""
        for status in edges:
            if self.registry._claim_status_edge(_SESSION, status, None):
                self._publish(status)


@pytest.fixture
async def session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[_Session]:
    from omnigent._fork import copilot_native_status

    monkeypatch.setattr(copilot_native_status, "_LOOK_S", 0.01)
    monkeypatch.setattr(copilot_native_status, "_WORKS_LOOK_S", 0.01)
    monkeypatch.setattr(copilot_native_status, "_REST_S", 0.1)
    monkeypatch.setattr(copilot_native_status, "_sessions", {})
    copilot_native_status._given_up.clear()  # the tests use the same ids
    session = _Session(tmp_path, monkeypatch)
    await session.launch()
    yield session
    await session.end_mirror()


async def _heard(session: _Session, status: str) -> None:
    await poll_until_async(lambda: session.heard[-1][0] == status, timeout_s=5, interval_s=0.005)


async def _stays(session: _Session) -> None:
    """Wait for longer than a session needs to be found at rest."""
    before = list(session.heard)
    await asyncio.sleep(0.4)  # custom-lint: disable=sleep-then-assert -- absence is checked
    assert session.heard == before


async def test_a_turn_with_tool_calls_runs_from_its_message_to_its_end(session: _Session) -> None:
    session.message()
    session.screen = _WORKS
    await session.writes(("user.message", {"content": "go"}), _START)
    # The delivery ends after the turn's start is in the log; the turn goes on for a minute.
    assert session.delivered() == "running"
    session.pane("running")
    await session.writes(*_CALLS)
    session.pane("idle", "running", "idle", "running")
    await _stays(session)
    # Each call of the model has its own start and end.
    ended = [("tool.execution_complete", {"toolCallId": "c1"}), ("assistant.turn_end", {})]
    await session.writes(*ended, _START, *_ANSWERS)
    session.screen = _RESTS
    session.pane("running", "idle")
    assert session.heard == [("running", None), ("running", "copilot:r2"), ("idle", "copilot:r2")]


@pytest.mark.parametrize("delivered_first", [True, False])
async def test_a_failed_turn_keeps_its_error_until_the_next_message(
    session: _Session, delivered_first: bool
) -> None:
    session.message()
    session.screen = _WORKS
    await session.writes(("user.message", {"content": "go"}), _START)
    if delivered_first:
        session.delivered()
    await session.writes(*_FAILS)
    session.screen = _RESTS
    # Copilot draws the error, and the screen is still a second later.
    session.pane("running", "idle")
    if not delivered_first:
        session.delivered()
    await _stays(session)
    after = session.heard[session.heard.index(("failed", "copilot:r2")) :]
    assert "running" not in [status for status, _ in after]

    before = list(session.heard)
    session.message()
    await session.writes(("user.message", {"content": "again"}), _START, *_ANSWERS)
    session.delivered()
    # The delivery's own idle can follow that of the log.
    assert session.heard[len(before) :] in (
        [("running", None), ("running", "copilot:r6"), ("idle", "copilot:r6")],
        [("running", None), ("running", "copilot:r6"), ("idle", "copilot:r6"), ("idle", None)],
    )


@pytest.mark.parametrize("delivered_first", [True, False])
async def test_an_interrupted_turn_ends_idle(session: _Session, delivered_first: bool) -> None:
    session.message()
    session.screen = _WORKS
    await session.writes(("user.message", {"content": "go"}), _START, *_CALLS)
    if delivered_first:
        session.delivered()
    await session.writes(("abort", {}))
    session.screen = _RESTS
    session.pane("running", "idle")
    if not delivered_first:
        session.delivered()
    assert session.heard[-1][0] == "idle"
    assert [status for status, _ in session.heard].count("running") == 2


async def test_idle_does_not_come_between_a_delivery_and_its_turn(session: _Session) -> None:
    session.message()
    session.pane("idle")
    assert session.delivered() == "running"
    session.screen = _WORKS
    await _stays(session)
    await session.writes(("user.message", {"content": "go"}), _START)
    assert session.heard == [("running", None), ("running", "copilot:r2")]


@pytest.mark.parametrize("screen", [_RESTS, _LOW], ids=["status-line", "low-terminal"])
async def test_a_command_without_a_turn_ends_when_the_terminal_rests(
    session: _Session, screen: str
) -> None:
    session.message()
    session.screen = _WORKS
    session.delivered()
    await _stays(session)
    session.screen = screen
    await _heard(session, "idle")
    # Nobody waits for the next turn any more, and the screen says nothing of its own.
    session.pane("running")
    await _stays(session)


async def test_a_delivery_that_still_types_is_not_over(session: _Session) -> None:
    """Copilot can load, or ask something, for long before it takes the message."""
    session.message()
    session.pane("running", "idle")
    await _stays(session)
    assert {status for status, _ in session.heard} == {"running"}


async def test_a_turn_whose_end_was_lost_does_not_run_for_ever(session: _Session) -> None:
    session.message()
    session.screen = _WORKS
    await session.writes(("user.message", {"content": "go"}), _START)
    session.delivered()
    session.screen = _RESTS
    await _heard(session, "idle")
    assert session.heard[-1] == ("idle", "copilot:r2")
    # It was at work after all.
    session.screen = _WORKS
    await session.writes(_START)
    assert session.heard[-1] == ("running", "copilot:r3")
    await session.writes(*_ANSWERS)
    assert session.heard[-1] == ("idle", "copilot:r3")


@pytest.mark.parametrize(
    "screen", [_WORKS, _ASKS, _LOW, ""], ids=["works", "asks", "low-terminal", "unreadable"]
)
async def test_an_open_turn_is_not_ended_by_a_screen_that_does_not_say_so(
    session: _Session, screen: str
) -> None:
    session.message()
    session.screen = screen
    await session.writes(("user.message", {"content": "go"}), _START)
    session.delivered()
    session.pane("idle")
    await _stays(session)
    assert session.heard[-1] == ("running", "copilot:r2")


async def test_a_message_that_was_not_delivered_keeps_its_error(session: _Session) -> None:
    session.message()
    session.delivered("failed")
    session.pane("running", "idle")
    await _stays(session)
    assert [status for status, _ in session.heard] in (
        ["running", "failed"],
        ["running", "failed", "idle"],
    )


@pytest.mark.parametrize("works", [True, False])
async def test_a_server_that_forgot_the_status_hears_it_again(
    session: _Session, works: bool
) -> None:
    session.message()
    session.screen = _WORKS
    await session.writes(("user.message", {"content": "go"}), _START)
    session.delivered()
    if not works:
        await session.writes(*_ANSWERS)
        session.screen = _RESTS
    session.heard.clear()
    session.registry.resync_session_statuses()
    session.pane("running", "idle")
    await _stays(session)
    assert session.heard == [("running" if works else "idle", None)]


async def test_a_stopped_session_is_idle(session: _Session) -> None:
    """Stop ends the terminal and the mirror first, and then says so."""
    session.message()
    session.screen = _WORKS
    await session.writes(("user.message", {"content": "go"}), _START)
    await session.end_mirror()
    assert session.delivered() == "idle"
    assert session.heard[-1] == ("idle", None)


async def test_a_terminal_that_is_gone_is_idle(
    session: _Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnigent._fork import copilot_native_hook_watch as watch

    async def end() -> None: ...

    monkeypatch.setitem(watch._terminals, session.folder, watch._Terminal(lambda: False, end))
    session.message()
    session.screen = _WORKS
    await session.writes(("user.message", {"content": "go"}), _START)
    assert session.delivered() == "idle"
    assert session.heard[-1] == ("idle", None)


async def test_the_terminals_of_other_agents_keep_their_status(session: _Session) -> None:
    await session.end_mirror()
    session.role("qwen-native")
    session.pane("running", "idle", "running")
    assert session.delivered() == "idle"
    assert [status for status, _ in session.heard] == ["running", "idle", "running", "idle"]


def _records_in(session: _Session, monkeypatch: pytest.MonkeyPatch, folder: Path) -> None:
    """Let the lock of the running Copilot be in *folder*, as the hook watch found it."""
    from omnigent._fork import copilot_native_hook_watch as watch

    folder.mkdir(exist_ok=True)
    lock = folder / "inuse.7.lock"
    lock.touch()
    seen = watch._Watch([], set(), locks={lock.name: lock}, began=0.0)
    monkeypatch.setitem(watch._watches, session.folder, seen)


async def test_a_prompt_typed_after_clear_runs_until_the_terminal_rests(
    session: _Session, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Copilot writes another recording then, so the followed log never has the turn."""
    from omnigent._fork import copilot_native_status

    _records_in(session, monkeypatch, tmp_path / "after-clear")
    session.screen = _WORKS
    session.pane("running", "idle", "running", "idle")
    await _stays(session)
    assert session.heard == [("running", None)]
    session.screen = _RESTS
    await _heard(session, "idle")
    known = copilot_native_status._sessions[_SESSION]
    await poll_until_async(lambda: not known.works(), interval_s=0.002)
    # And the next one.
    session.screen = _WORKS
    session.pane("running")
    assert session.heard[-1] == ("running", None)
    session.pane("idle")
    session.screen = _RESTS
    await _heard(session, "idle")
    assert [status for status, _ in session.heard] == ["running", "idle"] * 2


async def test_a_web_message_after_clear_runs_until_the_terminal_rests(
    session: _Session, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _records_in(session, monkeypatch, tmp_path / "after-clear")
    session.message()
    session.pane("running", "idle")
    await _stays(session)  # it is still being typed
    session.screen = _WORKS
    session.pane("running")
    assert session.delivered() == "running"
    await _stays(session)
    session.screen = _RESTS
    session.pane("idle")
    await _heard(session, "idle")
    assert {status for status, _ in session.heard[:-1]} == {"running"}


async def test_the_screen_alone_starts_nothing_while_the_log_is_followed(
    session: _Session, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _records_in(session, monkeypatch, session.log.parent)
    session.pane("running", "idle", "running")
    await _stays(session)
    assert [status for status, _ in session.heard] in ([], ["idle"])


async def test_the_screen_is_read_less_often_while_it_shows_work(
    session: _Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnigent._fork import copilot_native_status

    looks = 0

    def capture(_dir: Path) -> str:
        nonlocal looks
        looks += 1
        return session.screen

    monkeypatch.setattr(copilot_native_status, "_WORKS_LOOK_S", 0.3)
    session.message()
    session.screen = _WORKS
    await session.writes(("user.message", {"content": "go"}), _START)
    monkeypatch.setattr(bridge, "capture_copilot_pane", capture)
    session.delivered()
    await _stays(session)
    assert 1 <= looks <= 3
    # The turn's end comes from the log, so it does not wait for a look.
    await session.writes(*_ANSWERS)
    assert session.heard[-1] == ("idle", "copilot:r2")


async def test_nothing_is_kept_of_a_session_that_ended(session: _Session) -> None:
    from omnigent._fork import copilot_native_state, copilot_native_status

    session.message()
    session.screen = _WORKS
    await session.writes(("user.message", {"content": "go"}), _START)
    session.delivered()
    session.screen = _RESTS
    await _heard(session, "idle")  # without its end in the log
    await session.writes(_START, *_ANSWERS)
    assert session.log in copilot_native_state._ends
    await session.end_mirror()
    assert not copilot_native_status._sessions
    assert not copilot_native_state._given_up
    for table in (copilot_native_state._open_turns, copilot_native_state._ends):
        assert session.log not in table


async def test_a_message_outlives_a_mirror_that_starts_again(session: _Session) -> None:
    from omnigent._fork import copilot_native_status

    session.message()
    await session.end_mirror()
    known = copilot_native_status._sessions[_SESSION]
    assert known.log is None
    await session.launch()
    await poll_until_async(lambda: known.log, interval_s=0.002)
    session.pane("idle")
    assert session.delivered() == "running"
    session.screen = _WORKS
    await session.writes(("user.message", {"content": "go"}), _START)
    assert session.heard == [("running", None), ("running", "copilot:r2")]


async def test_the_message_that_starts_copilot_runs_from_its_delivery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The runner reports it before there is a terminal, and so before there is a mirror."""
    from omnigent._fork import copilot_native_status

    monkeypatch.setattr(copilot_native_status, "_sessions", {})
    session = _Session(tmp_path, monkeypatch)
    session.message()
    await session.launch()
    session.pane("idle")
    assert session.delivered() == "running"
    await session.end_mirror()


async def test_the_sessions_of_other_agents_leave_nothing_here(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Some of them never report the end of a turn."""
    from omnigent._fork import copilot_native_status

    sessions: dict[str, Any] = {}
    monkeypatch.setattr(copilot_native_status, "_sessions", sessions)
    registry = SessionResourceRegistry(terminal_registry=TerminalRegistry())
    queue: asyncio.Queue[Any] = asyncio.Queue()
    for number in range(100):
        registry.wake_session_terminal_watchers(f"ends-{number}")
        event = {"type": "session.status", "status": "idle"}
        runner_app.bounded_put(queue, event, cap=200, what="x", session_id=f"ends-{number}")
    assert not sessions
    for number in range(100):
        registry.wake_session_terminal_watchers(f"silent-{number}")
    monkeypatch.setattr(copilot_native_status, "_LAUNCH_S", -1.0)  # all are too old
    registry.wake_session_terminal_watchers("last")
    assert list(sessions) == ["last"]


async def test_the_runner_reports_a_delivery_through_this(
    session: _Session, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The real runner: its message starts the turn and its delivery does not end it."""
    from omnigent.runner.native import orchestration
    from tests.runner.conftest import _build_app_for_spec, _runner_client
    from tests.runner.native_helpers import _harness_spec

    async def created(*_: object, **__: object) -> None: ...

    monkeypatch.setattr(bridge, "_BRIDGE_ROOT", tmp_path / "bridges")
    monkeypatch.setattr(orchestration, "_auto_create_copilot_terminal", created)
    events: list[str] = []
    put = runner_app.bounded_put

    @functools.wraps(put)
    def noted(queue: Any, item: Any, **options: Any) -> None:
        size = queue.qsize()
        put(queue, item, **options)
        if queue.qsize() > size and isinstance(item, dict) and item["type"] == "session.status":
            events.append(item["status"])

    monkeypatch.setattr(runner_app, "bounded_put", noted)
    app, _ = await _build_app_for_spec(_harness_spec("copilot-native"))
    session.screen = _WORKS
    async with _runner_client(app) as client:
        agent = "880b5afda28ad55ff74cbeb9b5fc67fb"
        response = await client.post(
            "/v1/sessions", json={"session_id": _SESSION, "agent_id": agent}
        )
        assert response.status_code == 201, response.text
        await session.writes(("user.message", {"content": "go"}), _START)
        content = [{"type": "input_text", "text": "go"}]
        body = {"type": "message", "role": "user", "content": content, "agent_id": agent}
        response = await client.post(f"/v1/sessions/{_SESSION}/events", json=body)
        assert response.status_code == 202, response.text
        ended: Callable[[], bool] = lambda: not app.state.active_turns.get(_SESSION)  # noqa: E731
        await poll_until_async(ended, timeout_s=10, interval_s=0.01)
        await asyncio.sleep(0.05)
    assert events == ["running"]
