"""When a Claude terminal's idle and running reports reach the server.

A quiet pane before the first message is pasted must not end the turn, and an unchanged
"busy" after the Stop hook must not start one.
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from omnigent._fork import claude_native_turn_end as turn_end
from omnigent._fork.claude_native_turn_end import ClaudeIdleHold
from omnigent.harnesses.claude_native import bridge, forwarder
from omnigent.harnesses.claude_native.program_status import ClaudeProgramStatusPoller
from omnigent.harnesses.claude_native.status_file import SessionStatusPoller
from omnigent.runner.app import _session_event_queues_ref
from omnigent.runner.resource_registry import (
    CLAUDE_NATIVE_TERMINAL_ROLE,
    SessionResourceRegistry,
)
from tests._helpers.polling import poll_until_async
from tests.runner.conftest import _drain_session_event_queue
from tests.runner.helpers import make_test_terminal_instance
from tests.runner.test_claude_lifecycle_telemetry import (  # noqa: F401
    _SESSION,
    _Launch,
    launch,
)
from tests.runner.test_resource_registry import _observe_native_with_real_poller


def _statuses() -> list[object]:
    events = _drain_session_event_queue(_session_event_queues_ref.get(_SESSION))
    return [event["status"] for event in events if "status" in event]


async def test_pane_idle_before_the_paste_is_held_while_the_message_is_pending(
    launch: _Launch,  # noqa: F811
) -> None:
    resources = launch.resources
    resources.note_session_turn_started(_SESSION)

    launch.callbacks["on_idle"]()  # cold start: pane quiet, message not pasted yet
    # Negative check: let the publish callback queued on the loop run.
    await asyncio.sleep(0.1)  # custom-lint: disable=sleep-then-assert -- suppressed edge
    assert "idle" not in _statuses()
    assert resources.session_turn_is_active(_SESSION)

    turn_end.clear_prompt_submitted(str(launch.directory))  # delivery failed or finished
    launch.callbacks["on_idle"]()
    seen: list[object] = []
    await poll_until_async(lambda: seen.extend(_statuses()) or "idle" in seen)
    assert not resources.session_turn_is_active(_SESSION)


async def test_pane_idle_without_a_pending_message_still_publishes(
    launch: _Launch,  # noqa: F811
) -> None:
    launch.callbacks["on_idle"]()
    seen: list[object] = []
    await poll_until_async(lambda: seen.extend(_statuses()) or "idle" in seen)


@pytest.mark.parametrize(
    ("status", "role", "replay", "active", "transcript_holds", "held"),
    [
        ("idle", CLAUDE_NATIVE_TERMINAL_ROLE, None, True, True, True),
        ("idle", CLAUDE_NATIVE_TERMINAL_ROLE, None, True, False, False),
        ("idle", CLAUDE_NATIVE_TERMINAL_ROLE, None, True, OSError("unreadable"), False),
        ("idle", CLAUDE_NATIVE_TERMINAL_ROLE, None, False, True, False),
        ("idle", CLAUDE_NATIVE_TERMINAL_ROLE, 3, True, True, False),
        ("idle", "other", None, True, True, False),
        ("running", CLAUDE_NATIVE_TERMINAL_ROLE, None, True, True, False),
    ],
)
def test_idle_hold_holds_only_a_live_claude_turn_that_is_still_working(
    monkeypatch: pytest.MonkeyPatch,
    status: str,
    role: str,
    replay: int | None,
    active: bool,
    transcript_holds: bool | OSError,
    held: bool,
) -> None:
    def should_hold(path: Path | None, *, submit_key: str) -> bool:
        if isinstance(transcript_holds, OSError):
            raise transcript_holds
        return transcript_holds

    monkeypatch.setattr(turn_end, "should_hold_idle", should_hold)
    monkeypatch.setattr(bridge, "read_transcript_path", lambda bridge_dir: None)
    rechecks: list[object] = []
    loop = SimpleNamespace(
        call_later=None, call_soon_threadsafe=lambda _fn, *args: rechecks.append(args[1])
    )
    registry = SimpleNamespace(
        session_turn_is_active=lambda session_id: active,
        _published_status_edge=lambda session_id: None,
    )
    published: list[str] = []
    hold = ClaudeIdleHold(
        registry, _SESSION, loop, role, lambda *args, **kwargs: published.append(args[0])
    )

    assert hold.holds(status, None, None, True, replay) is held
    assert len(rechecks) == int(held)
    for recheck in rechecks:
        recheck()
    assert published == ["idle"] * held
    # A newer non-idle report cancels the pending recheck.
    hold.holds("running", None, None, True, None)
    for recheck in rechecks:
        recheck()
    assert published == ["idle"] * held


def test_idle_hold_gives_up_after_the_maximum_hold(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = [100.0]
    monkeypatch.setattr("time.monotonic", lambda: clock[0])
    monkeypatch.setattr(turn_end, "should_hold_idle", lambda path, *, submit_key: True)
    monkeypatch.setattr(bridge, "read_transcript_path", lambda bridge_dir: None)
    loop = SimpleNamespace(call_later=None, call_soon_threadsafe=lambda _fn, *args: None)
    registry = SimpleNamespace(session_turn_is_active=lambda session_id: True)
    hold = ClaudeIdleHold(registry, _SESSION, loop, CLAUDE_NATIVE_TERMINAL_ROLE, print)

    assert hold.holds("idle", None, None, True, None)
    clock[0] += turn_end.MAX_HOLD_SECONDS
    assert not hold.holds("idle", None, None, True, None)


_PROMPT = {"type": "user", "message": {"content": "go"}}
_TOOL_RESULT = {"type": "user", "message": {"content": [{"type": "tool_result"}]}}
_FINAL = {"type": "assistant", "message": {"content": [], "stop_reason": "end_turn"}}


class _WorkingClaude:
    """A Claude terminal under a real poller whose status file says it works."""

    def __init__(self, tick: Callable[[], None], statuses: list[str], status_file: Path) -> None:
        self._tick = tick
        self.statuses = statuses
        self._status_file = status_file
        self._modified = 1_000_000_000_000_000_000
        self.transcript = status_file.parent / "transcript.jsonl"

    def report(self, status: str, **fields: str) -> None:
        record = {"pid": 123, "sessionId": "claude", "kind": "interactive", "status": status}
        self._status_file.write_text(json.dumps({**record, **fields}), encoding="utf-8")
        self._modified += 1_000_000_000
        os.utime(self._status_file, ns=(self._modified, self._modified))

    def record(self, *records: object) -> None:
        with self.transcript.open("a", encoding="utf-8") as handle:
            handle.write("".join(json.dumps(record) + "\n" for record in records))

    def hook(self, name: str) -> None:
        bridge.record_hook_event(
            bridge.bridge_dir_for_conversation_id(_SESSION),
            {
                "hook_event_name": name,
                "session_id": "claude",
                "transcript_path": str(self.transcript),
            },
        )

    def stop(self, registry: SessionResourceRegistry) -> None:
        """The turn's last record, then the Stop hook, whose idle reaches the server."""
        self.record(_FINAL)
        self.hook("Stop")
        registry.note_external_session_status(_SESSION, "idle")

    async def tick(self) -> None:
        self._tick()
        await asyncio.sleep(0)

    async def tick_until_running_again(self) -> None:
        def reached() -> bool:
            self._tick()
            return self.statuses == ["running", "running"]

        await poll_until_async(reached, interval_s=0.01)


async def _working_claude(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[_WorkingClaude, SessionResourceRegistry]:
    monkeypatch.setattr(turn_end, "REPLAY_RECHECK_SECONDS", 0.01)
    monkeypatch.setattr(turn_end, "REPLAY_RECHECK_SLOW_SECONDS", 0.01)
    tick, statuses, registry, status_file = await _observe_native_with_real_poller(
        tmp_path, monkeypatch, _SESSION
    )
    claude = _WorkingClaude(tick, statuses, status_file)
    claude.record(_PROMPT)
    claude.hook("UserPromptSubmit")
    claude.report("busy")
    await claude.tick()
    assert statuses == ["running"]
    return claude, registry


async def test_a_finished_turn_is_not_running_again_while_claude_still_says_busy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    claude, registry = await _working_claude(tmp_path, monkeypatch)
    claude.stop(registry)

    for _ in range(5):  # the rechecks read the same "busy" again
        await claude.tick()
        await asyncio.sleep(0.02)
    assert claude.statuses == ["running"]
    assert not registry.session_turn_is_active(_SESSION)

    claude.report("idle")
    await claude.tick()
    assert claude.statuses == ["running"]  # the hook's idle already reached the server
    claude.report("busy")
    await claude.tick()
    assert claude.statuses == ["running", "running"]


async def test_a_redraw_after_stop_in_a_private_claude_folder_does_not_show_running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A managed connection's Claude writes its status file in the terminal's own folder."""
    monkeypatch.setattr(turn_end, "REPLAY_RECHECK_SECONDS", 0.01)
    private = tmp_path / "claude-config"
    instance = make_test_terminal_instance("claude", "main", tmp_path)
    instance.env["CLAUDE_CONFIG_DIR"] = str(private)
    tick, statuses, registry, _runner_file = await _observe_native_with_real_poller(
        tmp_path, monkeypatch, _SESSION, instance=instance
    )
    redraw = instance.start_idle_watcher_thread.call_args.kwargs["on_activity"]
    status_file = private / "sessions" / "123.json"
    status_file.parent.mkdir(parents=True)
    claude = _WorkingClaude(tick, statuses, status_file)
    claude.record(_PROMPT)
    claude.hook("UserPromptSubmit")
    claude.report("busy")
    await claude.tick()
    assert statuses == ["running"]

    claude.stop(registry)
    claude.report("idle")
    await claude.tick()
    redraw()
    await asyncio.sleep(0.05)  # custom-lint: disable=sleep-then-assert -- suppressed edge

    assert statuses == ["running"]
    assert not registry.session_turn_is_active(_SESSION)


async def test_a_turn_that_starts_while_the_idle_hold_reads_its_files_stays_running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The watcher reports "busy" on its own thread, in the middle of a recheck of the idle."""
    tick, statuses, registry, status_file = await _observe_native_with_real_poller(
        tmp_path, monkeypatch, _SESSION
    )
    claude = _WorkingClaude(tick, statuses, status_file)
    loop = asyncio.get_running_loop()
    call_later = loop.call_later
    monkeypatch.setattr(
        loop,
        "call_later",
        lambda delay, *call: call_later(0.01 if delay == 0.5 else delay, *call),
    )
    registry.note_session_turn_started(_SESSION)
    claude.report("idle")
    await claude.tick()
    assert statuses == []  # held: the message is not in the transcript yet
    claude.record(_PROMPT)
    turn_started = asyncio.Event()

    def read_transcript_path(_bridge_dir: Path) -> Path:
        if not turn_started.is_set():
            turn_started.set()
            claude.report("busy")
            watcher = threading.Thread(target=tick)
            watcher.start()
            watcher.join()
            # A hold that outlives the turn's start gives up at its next recheck.
            monkeypatch.setattr(turn_end, "MAX_HOLD_SECONDS", 0.0)
        return claude.transcript

    monkeypatch.setattr(bridge, "read_transcript_path", read_transcript_path)
    await asyncio.wait_for(turn_started.wait(), timeout=5)
    for _ in range(5):
        await claude.tick()
        await asyncio.sleep(0.03)

    assert statuses == ["running"]
    assert registry.session_turn_is_active(_SESSION)


async def _working_claude_with_osc(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[_WorkingClaude, SessionResourceRegistry, Callable[..., None]]:
    """A working Claude that also reports over OSC 7501, which then owns its status."""
    monkeypatch.setattr(turn_end, "REPLAY_RECHECK_SECONDS", 0.01)
    report_path = tmp_path / "program-status.json"

    def osc(state: str, **more: str) -> None:
        report = {"state": state, "app": "claude-code", **more}
        record = {"relay_pid": os.getpid(), "pid": 123, "status": report}
        report_path.write_text(json.dumps(record), encoding="utf-8")

    osc("working")
    tick, statuses, registry, status_file = await _observe_native_with_real_poller(
        tmp_path, monkeypatch, _SESSION, program_status_path=report_path
    )
    claude = _WorkingClaude(tick, statuses, status_file)
    claude.record(_PROMPT)
    claude.hook("UserPromptSubmit")
    claude.report("busy")
    await claude.tick()
    assert statuses == ["running"]
    return claude, registry, osc


async def test_a_new_message_right_after_stop_does_not_show_running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The status file still says busy when the report gets its "shell still running"."""
    claude, registry, osc = await _working_claude_with_osc(tmp_path, monkeypatch)
    claude.stop(registry)
    osc("working", message="1 shell still running")

    await claude.tick()
    claude.report("shell")
    for _ in range(3):
        await claude.tick()
        await asyncio.sleep(0.02)

    assert claude.statuses == ["running"]
    assert not registry.session_turn_is_active(_SESSION)


@pytest.mark.parametrize("ended_by", ["done", "shell"])
async def test_a_new_turn_after_claude_reported_its_end_shows_running_at_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ended_by: str
) -> None:
    """No transcript record and no new hook yet, as when a background task wakes Claude."""
    claude, registry, osc = await _working_claude_with_osc(tmp_path, monkeypatch)
    claude.stop(registry)
    if ended_by == "done":
        osc("done")
        await claude.tick()
    else:
        claude.report("shell")
        await claude.tick()
        await claude.tick()  # the report is read before the file
    assert claude.statuses == ["running"]

    claude.report("busy")
    osc("working", message="next")
    await claude.tick()
    if ended_by == "shell":
        await claude.tick()

    assert claude.statuses == ["running", "running"]
    assert registry.session_turn_is_active(_SESSION)


async def test_the_shell_of_the_turn_before_does_not_end_a_new_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The status file still says shell when the message arrives and its prompt is written."""
    claude, registry, osc = await _working_claude_with_osc(tmp_path, monkeypatch)
    claude.stop(registry)
    claude.report("shell")
    await claude.tick()
    await claude.tick()

    registry.note_session_turn_started(_SESSION)
    osc("working", message="next")
    await claude.tick()
    claude.record(_PROMPT)
    await asyncio.sleep(0.6)  # custom-lint: disable=sleep-then-assert -- a held idle is read again
    assert registry.session_turn_is_active(_SESSION)

    claude.report("busy")
    await claude.tick()
    claude.record(_FINAL)
    claude.report("shell")
    await claude.tick()
    registry.note_external_session_status(_SESSION, "idle")
    await claude.tick()
    assert not registry.session_turn_is_active(_SESSION)


def _tool_still_runs(claude: _WorkingClaude, registry: SessionResourceRegistry) -> None:
    claude.record(_TOOL_RESULT)


def _message_is_pending(claude: _WorkingClaude, registry: SessionResourceRegistry) -> None:
    turn_end.note_prompt_submitted(
        str(bridge.bridge_dir_for_conversation_id(_SESSION)), claude.transcript
    )


def _tunnel_reconnects(claude: _WorkingClaude, registry: SessionResourceRegistry) -> None:
    registry.resync_session_statuses()


def _dialog_is_open(claude: _WorkingClaude, registry: SessionResourceRegistry) -> None:
    claude.report("waiting", waitingFor="dialog open")


def _queued_compact_starts(claude: _WorkingClaude, registry: SessionResourceRegistry) -> None:
    claude.hook("PreCompact")  # the transcript shows nothing until the summary is written


@pytest.mark.parametrize(
    "still_working",
    [
        _tool_still_runs,
        _message_is_pending,
        _tunnel_reconnects,
        _dialog_is_open,
        _queued_compact_starts,
    ],
)
async def test_claude_that_works_after_a_stop_shows_running(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    still_working: Callable[[_WorkingClaude, SessionResourceRegistry], None],
) -> None:
    claude, registry = await _working_claude(tmp_path, monkeypatch)
    claude.stop(registry)
    still_working(claude, registry)
    await claude.tick()
    turn_end.clear_prompt_submitted(str(bridge.bridge_dir_for_conversation_id(_SESSION)))
    assert claude.statuses == ["running", "running"]
    assert registry.session_turn_is_active(_SESSION)


@pytest.mark.parametrize("quiet_for", [0.0, 3600.0])
async def test_claude_that_goes_on_by_itself_shows_running_once_its_prompt_is_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, quiet_for: float
) -> None:
    """A message was queued, or another Stop hook ran for long and then blocked the stop."""
    claude, registry = await _working_claude(tmp_path, monkeypatch)
    claude.stop(registry)
    written = time.time() - quiet_for
    os.utime(claude.transcript, (written, written))
    for _ in range(3):
        await claude.tick()
        await asyncio.sleep(0.02)
    assert claude.statuses == ["running"]

    claude.record(_PROMPT)
    await claude.tick_until_running_again()
    assert registry.session_turn_is_active(_SESSION)


async def test_a_background_command_that_wakes_claude_shows_running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    claude, registry = await _working_claude(tmp_path, monkeypatch)
    claude.stop(registry)
    claude.report("shell")
    await claude.tick()
    assert claude.statuses == ["running"]

    claude.report("busy")  # the transcript does not show the new prompt yet
    await claude.tick()
    assert claude.statuses == ["running", "running"]


@pytest.mark.parametrize(
    ("age", "delay"),
    [(0.0, turn_end.REPLAY_RECHECK_SECONDS), (3600.0, turn_end.REPLAY_RECHECK_SLOW_SECONDS)],
)
def test_a_quiet_transcript_is_read_again_less_often(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, age: float, delay: float
) -> None:
    transcript = tmp_path / "t.jsonl"
    transcript.write_text(json.dumps(_FINAL) + "\n", encoding="utf-8")
    written = time.time() - age
    os.utime(transcript, (written, written))
    monkeypatch.setattr(bridge, "read_transcript_path", lambda bridge_dir: transcript)
    monkeypatch.setattr(forwarder, "_last_observer_hook_name", lambda bridge_dir: "Stop")
    scheduled: list[object] = []
    loop = SimpleNamespace(
        call_later=lambda *call: scheduled.append(call),
        call_soon_threadsafe=lambda callback, *args: callback(*args),
    )
    poller = object()
    registry = SimpleNamespace(
        _published_status_edge=lambda session_id: ("idle", None),
        _status_pollers={_SESSION: poller},
    )
    hold = ClaudeIdleHold(registry, _SESSION, loop, CLAUDE_NATIVE_TERMINAL_ROLE, print)

    assert hold.holds("running", None, None, True, 3)
    assert scheduled == [(delay, turn_end._read_again, poller)]


@pytest.mark.parametrize("with_osc", [False, True])
def test_reading_again_requests_what_a_resync_requests(with_osc: bool) -> None:
    def requested(ask: Callable[[Any], None]) -> list[bool]:
        file = SessionStatusPoller(
            on_status=print, pane_pid_getter=lambda: None, session_id_getter=lambda: None
        )
        poller = ClaudeProgramStatusPoller(SimpleNamespace(), file, print) if with_osc else file
        ask(poller)
        return [source._resync_requested for source in (poller, file)]

    assert requested(turn_end._read_again) == requested(lambda poller: poller.resync())
