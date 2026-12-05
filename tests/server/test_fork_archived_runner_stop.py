"""A runner relaunched for an archived session is stopped after its turn, never before it."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from omnigent.server import fork_archived_runner_stop as stopper
from omnigent.server.routes._sessions import orchestration


class _Store:
    """Session activity that follows a script of ``(archived, live_status)`` rows."""

    def __init__(self, *rows: tuple[bool, str | None] | None) -> None:
        self._rows = list(rows)
        self.reads = 0

    def get_session_activity(self, session_ids: list[str]) -> dict[str, Any]:
        row = self._rows[min(self.reads, len(self._rows) - 1)]
        self.reads += 1
        if row is None:
            return {}
        archived, live_status = row
        return {
            sid: SimpleNamespace(archived=archived, live_status=live_status) for sid in session_ids
        }


@pytest.fixture
def scheduled(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, ...]]:
    calls: list[tuple[Any, ...]] = []
    monkeypatch.setattr(
        orchestration, "_spawn_archive_stop", lambda *args, **kwargs: calls.append((*args, kwargs))
    )
    monkeypatch.setattr(orchestration, "get_server_runner_router", lambda: "router")
    monkeypatch.setattr(
        orchestration, "_session_status_from_cache", lambda _sid, status: status or "idle"
    )
    monkeypatch.setattr(stopper, "_POLL_S", 0.0)
    return calls


def _launch(runner_id: str = "runner_new", error_code: str | None = None) -> Any:
    async def original(*_args: Any, **_kwargs: Any) -> Any:
        return SimpleNamespace(runner_id=runner_id, error_code=error_code)

    return stopper.wrap_launch_runner_on_host(original)


async def _launch_and_watch(store: _Store, runner_id: str = "runner_new") -> Any:
    attempt = await _launch(runner_id)(SimpleNamespace(id="conv_a"), store, "registry", "conn")
    await asyncio.gather(*stopper._pending)
    return attempt


def test_the_stop_waits_for_the_relaunched_turn(scheduled: list[tuple[Any, ...]]) -> None:
    # Launch check, then two polls while the message's turn has not started, then running.
    store = _Store((True, None), (True, "idle"), (True, "idle"), (True, "running"))
    attempt = asyncio.run(_launch_and_watch(store))
    assert attempt.runner_id == "runner_new"
    assert store.reads == 4
    assert scheduled == [("conv_a", store, "router", "registry", {"after_turn": True})]


def test_a_relaunch_with_no_turn_is_stopped_after_the_wait(
    scheduled: list[tuple[Any, ...]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(stopper, "_TURN_START_WAIT_S", 0.05)
    monkeypatch.setattr(stopper, "_POLL_S", 0.01)
    asyncio.run(_launch_and_watch(_Store((True, None), (True, "idle"))))
    assert len(scheduled) == 1


def test_an_undo_during_the_wait_cancels_the_stop(scheduled: list[tuple[Any, ...]]) -> None:
    asyncio.run(_launch_and_watch(_Store((True, None), (True, "idle"), (False, "idle"))))
    assert scheduled == []


@pytest.mark.parametrize(
    ("row", "runner_id", "error_code"),
    [
        ((False, None), "runner_new", None),
        (None, "runner_new", None),
        ((True, None), "runner_new", "harness_not_configured"),
        ((True, None), "move:claim", None),
    ],
)
def test_other_launches_start_no_watcher(
    scheduled: list[tuple[Any, ...]],
    monkeypatch: pytest.MonkeyPatch,
    row: tuple[bool, str | None] | None,
    runner_id: str,
    error_code: str | None,
) -> None:
    from omnigent.server import managed_hosts

    monkeypatch.setattr(managed_hosts, "is_move_claim", lambda value: value.startswith("move:"))

    async def run() -> None:
        await _launch(runner_id, error_code)(SimpleNamespace(id="conv_b"), _Store(row), "r", "c")
        assert not stopper._pending

    asyncio.run(run())
    assert scheduled == []


def test_the_sessions_facade_launch_is_wrapped() -> None:
    from omnigent.server.routes import sessions
    from omnigent.server.routes._sessions import helpers

    assert sessions._launch_runner_on_host is not helpers._launch_runner_on_host_impl
    assert sessions._launch_runner_on_host.__wrapped__ is helpers._launch_runner_on_host_impl
