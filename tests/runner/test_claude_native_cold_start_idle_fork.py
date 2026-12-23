"""A quiet pane before the first message is pasted must not end the turn (W-203)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from omnigent._fork import claude_native_turn_end as turn_end
from omnigent._fork.claude_native_turn_end import ClaudeIdleHold
from omnigent.harnesses.claude_native import bridge
from omnigent.runner.app import _session_event_queues_ref
from omnigent.runner.resource_registry import CLAUDE_NATIVE_TERMINAL_ROLE
from tests._helpers.polling import poll_until_async
from tests.runner.conftest import _drain_session_event_queue
from tests.runner.test_claude_lifecycle_telemetry import (  # noqa: F401
    _SESSION,
    _Launch,
    launch,
)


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
