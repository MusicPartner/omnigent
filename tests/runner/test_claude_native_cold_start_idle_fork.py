"""When a Claude terminal's idle and running reports reach the server.

A quiet pane before the first message is pasted must not end the turn, and an unchanged
"busy" after the Stop hook must not start one.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import pytest

from omnigent._fork import claude_native_turn_end as turn_end
from omnigent._fork.claude_native_turn_end import ClaudeIdleHold
from omnigent.harnesses.claude_native import bridge
from omnigent.runner.app import _session_event_queues_ref
from omnigent.runner.resource_registry import (
    CLAUDE_NATIVE_TERMINAL_ROLE,
    SessionResourceRegistry,
)
from tests._helpers.polling import poll_until_async
from tests.runner.conftest import _drain_session_event_queue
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
    registry = SimpleNamespace(session_turn_is_active=lambda session_id: active)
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
    tick, statuses, registry, status_file = await _observe_native_with_real_poller(
        tmp_path, monkeypatch, _SESSION
    )
    claude = _WorkingClaude(tick, statuses, status_file)
    claude.record(_PROMPT)
    bridge.record_hook_event(
        bridge.bridge_dir_for_conversation_id(_SESSION),
        {
            "hook_event_name": "UserPromptSubmit",
            "session_id": "claude",
            "transcript_path": str(claude.transcript),
        },
    )
    claude.report("busy")
    await claude.tick()
    assert statuses == ["running"]
    return claude, registry


async def test_a_finished_turn_is_not_running_again_while_claude_still_says_busy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    claude, registry = await _working_claude(tmp_path, monkeypatch)
    claude.record(_FINAL)
    registry.note_external_session_status(_SESSION, "idle")  # the Stop hook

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


@pytest.mark.parametrize(
    "still_working", [_tool_still_runs, _message_is_pending, _tunnel_reconnects, _dialog_is_open]
)
async def test_claude_that_works_after_a_stop_shows_running(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    still_working: Callable[[_WorkingClaude, SessionResourceRegistry], None],
) -> None:
    claude, registry = await _working_claude(tmp_path, monkeypatch)
    claude.record(_FINAL)
    registry.note_external_session_status(_SESSION, "idle")
    still_working(claude, registry)
    await claude.tick()
    turn_end.clear_prompt_submitted(str(bridge.bridge_dir_for_conversation_id(_SESSION)))
    assert claude.statuses == ["running", "running"]
    assert registry.session_turn_is_active(_SESSION)


async def test_claude_that_goes_on_by_itself_shows_running_once_its_prompt_is_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A background command ends, or a message was queued: busy never changed in between."""
    claude, registry = await _working_claude(tmp_path, monkeypatch)
    claude.record(_FINAL)
    registry.note_external_session_status(_SESSION, "idle")
    await claude.tick()
    assert claude.statuses == ["running"]

    claude.record(_PROMPT)
    await claude.tick_until_running_again()
    assert registry.session_turn_is_active(_SESSION)


async def test_a_background_command_that_wakes_claude_shows_running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    claude, registry = await _working_claude(tmp_path, monkeypatch)
    claude.record(_FINAL)
    registry.note_external_session_status(_SESSION, "idle")
    claude.report("shell")
    await claude.tick()
    assert claude.statuses == ["running"]

    claude.report("busy")  # the transcript does not show the new prompt yet
    await claude.tick()
    assert claude.statuses == ["running", "running"]


@pytest.mark.parametrize(("age", "asks_again"), [(0.0, True), (3600.0, False)])
def test_an_old_transcript_is_not_read_again_and_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, age: float, asks_again: bool
) -> None:
    transcript = tmp_path / "t.jsonl"
    transcript.write_text(json.dumps(_FINAL) + "\n", encoding="utf-8")
    written = time.time() - age
    os.utime(transcript, (written, written))
    monkeypatch.setattr(bridge, "read_transcript_path", lambda bridge_dir: transcript)
    scheduled: list[object] = []
    loop = SimpleNamespace(call_later=lambda delay, callback: scheduled.append(callback))
    poller = SimpleNamespace(resync=print)
    registry = SimpleNamespace(
        _published_status_edge=lambda session_id: ("idle", None),
        _status_pollers={_SESSION: poller},
    )
    hold = ClaudeIdleHold(registry, _SESSION, loop, CLAUDE_NATIVE_TERMINAL_ROLE, print)

    assert hold.holds("running", None, None, True, 3)
    assert scheduled == [poller.resync] * asks_again
