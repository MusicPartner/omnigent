"""A runner relaunched for an archived session gets the archive teardown scheduled."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from omnigent.server import fork_archived_runner_stop
from omnigent.server.routes._sessions import orchestration


class _Store:
    def __init__(self, archived: bool | None) -> None:
        self._archived = archived

    def get_session_activity(self, session_ids: list[str]) -> dict[str, Any]:
        if self._archived is None:
            return {}
        return {sid: SimpleNamespace(archived=self._archived) for sid in session_ids}


@pytest.fixture
def scheduled(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, ...]]:
    calls: list[tuple[Any, ...]] = []

    async def turn_may_be_running(*_args: Any) -> bool:
        return True

    monkeypatch.setattr(
        orchestration,
        "_spawn_archive_stop",
        lambda *args, **kwargs: calls.append((*args, kwargs)),
    )
    monkeypatch.setattr(orchestration, "_turn_may_be_running", turn_may_be_running)
    monkeypatch.setattr(orchestration, "get_server_runner_router", lambda: "router")
    return calls


def _launch(runner_id: str = "runner_new", error_code: str | None = None) -> Any:
    async def original(*_args: Any, **_kwargs: Any) -> Any:
        return SimpleNamespace(runner_id=runner_id, error_code=error_code)

    return fork_archived_runner_stop.wrap_launch_runner_on_host(original)


def test_relaunch_for_an_archived_session_schedules_the_teardown(
    scheduled: list[tuple[Any, ...]],
) -> None:
    store = _Store(archived=True)
    conv = SimpleNamespace(id="conv_archived")
    attempt = asyncio.run(_launch()(conv, store, "registry", "host_conn"))
    assert attempt.runner_id == "runner_new"
    assert scheduled == [("conv_archived", store, "router", "registry", {"after_turn": True})]


@pytest.mark.parametrize(
    ("archived", "runner_id", "error_code"),
    [
        (False, "runner_new", None),
        (None, "runner_new", None),
        (True, "runner_new", "harness_not_configured"),
        (True, "move:claim", None),
    ],
)
def test_other_launches_schedule_nothing(
    scheduled: list[tuple[Any, ...]],
    monkeypatch: pytest.MonkeyPatch,
    archived: bool | None,
    runner_id: str,
    error_code: str | None,
) -> None:
    from omnigent.server import managed_hosts

    monkeypatch.setattr(managed_hosts, "is_move_claim", lambda value: value.startswith("move:"))
    conv = SimpleNamespace(id="conv_live")
    asyncio.run(_launch(runner_id, error_code)(conv, _Store(archived), "registry", "host_conn"))
    assert scheduled == []


def test_the_sessions_facade_launch_is_wrapped() -> None:
    from omnigent.server.routes import sessions
    from omnigent.server.routes._sessions import helpers

    assert sessions._launch_runner_on_host is not helpers._launch_runner_on_host_impl
    assert sessions._launch_runner_on_host.__wrapped__ is helpers._launch_runner_on_host_impl
