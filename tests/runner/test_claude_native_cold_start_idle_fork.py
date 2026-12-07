"""A quiet pane before the first message is pasted must not end the turn (W-203)."""

from __future__ import annotations

import asyncio

from omnigent._fork import claude_native_turn_end as turn_end
from omnigent.runner.app import _session_event_queues_ref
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
