"""Native panes waiting on an approval are not reaped; an undeliverable verdict is surfaced."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from omnigent.harnesses.codex_native import forwarder as fwd
from omnigent.runner import create_runner_app
from omnigent.runner.fork_approval_delivery import pane_waits_on_approval
from omnigent.runner.resource_registry import CODEX_NATIVE_TERMINAL_ROLE
from omnigent.runner.session_init_protocol import (
    SESSION_INIT_PAYLOAD_KEY,
    SESSION_INIT_PROTOCOL_VERSION,
    RunnerSessionInitEnvelope,
    RunnerSessionInitSnapshot,
)
from omnigent.runtime.harnesses.process_manager import NoLiveHarnessError
from omnigent.terminals import TerminalRegistry
from tests.runner.conftest import _FakeProcessManager, _runner_client, _ScriptedHarnessClient
from tests.runner.helpers import NullServerClient, make_test_terminal_instance

_APPROVAL = {
    "type": "approval",
    "data": {"elicitation_id": "elicit_codex_a1", "action": "accept"},
}


class _NoLiveHarnessManager(_FakeProcessManager):
    """Process manager whose harness subprocess is gone once ``gone`` is set (reaped)."""

    gone = False

    async def get_client(self, conversation_id: str, harness: str, env: Any = None) -> Any:
        if self.gone:
            raise NoLiveHarnessError("no live harness")
        return await super().get_client(conversation_id, harness, env)


async def _register_session(client: httpx.AsyncClient, session_id: str, harness: str) -> None:
    envelope = RunnerSessionInitEnvelope(
        protocol_version=SESSION_INIT_PROTOCOL_VERSION,
        server_version="0.16.0",
        session_id=session_id,
        agent_id="ag_worker",
        snapshot=RunnerSessionInitSnapshot(created_at=1, updated_at=1, harness_override=harness),
    )
    response = await client.post(
        "/v1/sessions",
        json={
            "session_id": session_id,
            "agent_id": "ag_worker",
            SESSION_INIT_PAYLOAD_KEY: envelope.model_dump(mode="json"),
        },
    )
    assert response.status_code == 201, response.text


def _drain(app: FastAPI, session_id: str) -> list[dict[str, Any]]:
    queue = app.state.session_event_queues.get(session_id)
    events: list[dict[str, Any]] = []
    while queue is not None and not queue.empty():
        event = queue.get_nowait()
        if event is not None:
            events.append(event)
    return events


def _failed_statuses(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [e for e in events if e.get("type") == "session.status" and e.get("status") == "failed"]


class _SnapshotServerClient(NullServerClient):
    """Server client whose session snapshot lists the given pending approval cards."""

    def __init__(self, pending_elicitations: list[dict[str, Any]]) -> None:
        self._body = {"status": "idle", "pending_elicitations": pending_elicitations}

    async def get(self, url: str, **kwargs: Any) -> httpx.Response:
        return httpx.Response(200, json=self._body, request=httpx.Request("GET", url))


@pytest.mark.asyncio
@pytest.mark.parametrize("role", [CODEX_NATIVE_TERMINAL_ROLE])
@pytest.mark.parametrize("pending", [True, False])
async def test_pane_reaper_keeps_a_native_pane_that_waits_on_an_approval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, role: str, pending: bool
) -> None:
    terminal_registry = TerminalRegistry()
    cards = [{"type": "response.elicitation_request", "elicitation_id": "elicit_a1"}]
    app = create_runner_app(
        process_manager=_FakeProcessManager(_ScriptedHarnessClient([])),  # type: ignore[arg-type]
        server_client=_SnapshotServerClient(cards if pending else []),  # type: ignore[arg-type]
        terminal_registry=terminal_registry,
        native_pane_idle_timeout_s=3600,
    )
    session_id = "conv_waits"
    registry = app.state.session_resource_registry
    closed: list[str] = []

    def terminal_role(*_args: object) -> str:
        return role

    async def close_terminal(conv_id: str, terminal_id: str) -> bool:
        closed.append(conv_id)
        return True

    monkeypatch.setattr(registry, "terminal_resource_role", terminal_role)
    monkeypatch.setattr(registry, "close_terminal", close_terminal)
    async with _runner_client(app) as client:
        await _register_session(client, session_id, "codex-native")
    terminal_registry._by_conversation[session_id] = {
        ("codex", "main"): make_test_terminal_instance("codex", "main", tmp_path / session_id)
    }
    reaper = app.state.native_pane_reaper
    (pane,) = reaper._list_native_panes()

    await reaper._reap(pane)

    # An unanswered card keeps the pane (and the forwarder or reader that would
    # receive the verdict); without one the idle pane is closed as before.
    assert closed == ([] if pending else [session_id])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("harness", "forwarder_alive", "turn_running", "surfaced"),
    [
        ("claude-sdk", False, True, True),
        ("codex-native", False, True, True),
        # A late click on a turn that already finished changes nothing.
        ("claude-sdk", False, False, False),
        ("codex-native", False, False, False),
        # A live forwarder collects the verdict by re-posting; the 409 is expected.
        ("codex-native", True, True, False),
        # Other native harnesses never have a subprocess to receive it.
        ("claude-native", False, True, False),
    ],
)
async def test_undeliverable_verdict_is_logged_and_flags_a_running_turn(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    harness: str,
    forwarder_alive: bool,
    turn_running: bool,
    surfaced: bool,
) -> None:
    manager = _NoLiveHarnessManager(_ScriptedHarnessClient([]))
    app = create_runner_app(
        process_manager=manager,  # type: ignore[arg-type]
        server_client=NullServerClient(),  # type: ignore[arg-type]
    )
    session_id = "conv_undelivered"

    def turn_is_active(_session_id: str) -> bool:
        return turn_running

    monkeypatch.setattr(
        app.state.session_resource_registry, "session_turn_is_active", turn_is_active
    )
    tracker = fwd._CodexElicitationTaskTracker(session_id if forwarder_alive else None)
    try:
        async with _runner_client(app) as client:
            await _register_session(client, session_id, harness)
            manager.gone = True
            _drain(app, session_id)
            with caplog.at_level(logging.WARNING, logger="omnigent.runner.app"):
                response = await client.post(f"/v1/sessions/{session_id}/events", json=_APPROVAL)
    finally:
        await tracker.close()

    assert response.status_code == 409
    failed = _failed_statuses(_drain(app, session_id))
    assert bool(failed) is surfaced
    if surfaced:
        assert failed[0]["error"]["code"] == "approval_verdict_undelivered"
    undelivered = [r for r in caplog.records if "cannot be delivered" in r.getMessage()]
    # Logged whenever nothing can receive it, even when the turn is already over.
    assert bool(undelivered) is (harness != "claude-native" and not forwarder_alive)
    if undelivered:
        assert session_id in undelivered[0].getMessage()
        assert "elicit_codex_a1" in undelivered[0].getMessage()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "body", "waits"),
    [
        (200, {"pending_elicitations": [{"elicitation_id": "elicit_a1"}]}, True),
        (200, {"pending_elicitations": []}, False),
        # An answer that lists no cards is not a pending card.
        (503, {"pending_elicitations": [{}]}, False),
        (200, [], False),
        # The server cannot be asked: keep the pane.
        (200, "not json", True),
        (None, None, True),
    ],
)
async def test_pane_waits_on_approval(status: int | None, body: object, waits: bool) -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        if status is None:
            raise httpx.ConnectError("server unreachable", request=request)
        if isinstance(body, str):
            return httpx.Response(status, text=body)
        return httpx.Response(status, json=body)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(answer), base_url="http://server.test"
    ) as server_client:
        assert await pane_waits_on_approval(server_client, "conv_waits", {}) is waits
