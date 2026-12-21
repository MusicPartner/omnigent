"""A harness parked on an approval or question is never idle-reaped, and a verdict that
still finds no harness is reported instead of dropped."""

from __future__ import annotations

import asyncio
import contextlib
import time
from pathlib import Path
from typing import Any, cast

import httpx
import pytest

from omnigent.harnesses.codex_native import forwarder as codex_forwarder
from omnigent.runner import create_runner_app, pending_approvals
from omnigent.runtime import pending_elicitations
from omnigent.runtime.harnesses.process_manager import HarnessProcessManager, _SubprocessEntry
from tests.runner.helpers import NullServerClient
from tests.runner.test_runner_dispatch import _drain_failed_status_event, _runner_test_client
from tests.runtime.harnesses.test_process_manager import (
    _FakeEndpoint,
    _FakeReapProc,
    _SlowCloseClient,
)

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def _clean_registries() -> Any:
    pending_approvals.reset_for_tests()
    yield
    pending_approvals.reset_for_tests()
    for pending in pending_elicitations.snapshot_for("conv_wait"):
        pending_elicitations.resolve("conv_wait", pending["elicitation_id"])


def _stale_entry() -> _SubprocessEntry:
    entry = _SubprocessEntry(
        _FakeReapProc(),
        _SlowCloseClient(0.0),
        _FakeEndpoint(),
        "claude-sdk",
    )  # type: ignore[arg-type]
    entry.last_used_at = time.monotonic() - 3600
    return entry


@pytest.mark.parametrize("awaiting_human", [True, False])
async def test_reaper_spares_conversation_waiting_for_a_human(
    tmp_path: Path, awaiting_human: bool
) -> None:
    """A stale entry is reaped only when nothing is waiting for a human verdict."""
    mgr = HarnessProcessManager(idle_timeout_s=0.5, reaper_interval_s=0.05, tmp_parent=tmp_path)
    entry = _stale_entry()
    mgr._entries = {"conv_wait": entry}
    mgr.set_human_wait_check(lambda conv_id: awaiting_human and conv_id == "conv_wait")

    reaper = asyncio.create_task(mgr._idle_reaper_loop())
    try:
        await asyncio.sleep(0.5)  # custom-lint: disable=sleep-then-assert -- no event
        assert entry.process.killed is not awaiting_human
    finally:
        reaper.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await reaper


async def test_release_guard_spares_conversation_waiting_for_a_human(tmp_path: Path) -> None:
    """A wait that starts after the reaper's snapshot still blocks the teardown."""
    mgr = HarnessProcessManager(idle_timeout_s=0.5, reaper_interval_s=60.0, tmp_parent=tmp_path)
    entry = _stale_entry()
    mgr._entries = {"conv_wait": entry}
    mgr.set_human_wait_check(lambda _conv_id: True)

    await mgr.release("conv_wait", only_if_idle_cutoff=time.monotonic())

    assert not entry.process.killed
    assert mgr.has_session("conv_wait")


async def test_runner_reports_each_kind_of_pending_human_wait(tmp_path: Path) -> None:
    """The runner's predicate sees runner-parked verdicts and published elicitations."""
    mgr = HarnessProcessManager(tmp_parent=tmp_path)
    create_runner_app(
        process_manager=mgr,
        server_client=NullServerClient(),  # type: ignore[arg-type]
    )
    assert not mgr._is_awaiting_human("conv_wait")

    waiter = asyncio.create_task(
        pending_approvals.wait_for_user_verdict(
            elicitation_id="elicit_runner",
            conversation_id="conv_wait",
            publish_event=lambda *_: None,
        )
    )
    await asyncio.sleep(0)
    assert mgr._is_awaiting_human("conv_wait")
    waiter.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await waiter
    assert not mgr._is_awaiting_human("conv_wait")

    pending_elicitations.record_publish(
        "conv_wait",
        {"type": "response.elicitation_request", "elicitation_id": "elicit_sdk", "params": {}},
    )
    assert mgr._is_awaiting_human("conv_wait")


async def test_codex_tracker_reports_pending_wait_until_it_finishes() -> None:
    """A Codex hook wait counts for its own session only, and stops counting once done."""
    tracker = codex_forwarder._CodexElicitationTaskTracker()
    task = asyncio.create_task(asyncio.sleep(60))
    tracker._pending[task] = codex_forwarder._PendingCodexElicitation(
        thread_id="thread_a",
        turn_id="turn_a",
        request_id=7,
        elicitation_id="elicit_codex_a",
        session_id="conv_wait",
    )
    assert codex_forwarder.has_pending_elicitation("conv_wait")
    assert not codex_forwarder.has_pending_elicitation("conv_other")

    await tracker.close()
    assert not codex_forwarder.has_pending_elicitation("conv_wait")


@pytest.mark.parametrize("turn_in_flight", [True, False])
async def test_verdict_for_reaped_harness_is_logged_and_fails_only_a_running_turn(
    caplog: pytest.LogCaptureFixture, turn_in_flight: bool
) -> None:
    """A verdict with no live harness always warns, but only fails a turn still in flight."""

    class _ReapedManager:
        async def get_client(self, *_args: object, **_kwargs: object) -> httpx.AsyncClient:
            from omnigent.runtime.harnesses.process_manager import NoLiveHarnessError

            raise NoLiveHarnessError("reaped")

    app = create_runner_app(
        process_manager=cast(HarnessProcessManager, _ReapedManager()),
        server_client=NullServerClient(),  # type: ignore[arg-type]
    )
    if turn_in_flight:
        app.state.active_turns["conv_wait"] = None
    caplog.set_level("WARNING", logger="omnigent.runner.app")
    async with _runner_test_client(app) as http:
        resp = await http.post(
            "/v1/sessions/conv_wait/events",
            json={
                "type": "approval",
                "data": {"elicitation_id": "elicit_late", "action": "accept"},
            },
        )
    failed = await _drain_failed_status_event(
        app.state.session_event_queues, "conv_wait", timeout=1
    )

    assert resp.status_code == 409
    if turn_in_flight:
        assert failed is not None
        assert failed["error"]["code"] == "approval_verdict_undelivered"
    else:
        assert failed is None
    assert any(
        "conv_wait" in record.getMessage() and "elicit_late" in record.getMessage()
        for record in caplog.records
    )
