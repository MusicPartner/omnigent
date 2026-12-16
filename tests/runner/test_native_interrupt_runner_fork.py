"""Fork-owned tests for the native interrupt runner, kept out of the upstream test file."""

from __future__ import annotations

import asyncio
import uuid
from types import SimpleNamespace

import pytest
from fastapi.responses import Response

from tests.budgets import budget
from tests.runner.conftest import _FakeProcessManager, _ScriptedHarnessClient
from tests.runner.helpers import NullServerClient
from tests.runner.test_native_interrupt_runner import _FakeResourceRegistry, _make_runner


@pytest.fixture(autouse=True)
def _windows_codex_stop(monkeypatch: pytest.MonkeyPatch) -> None:
    """The torn-down Codex stop is the Windows path; pin it on every runner."""
    from omnigent.runner.native import windows_interrupt

    monkeypatch.setattr(windows_interrupt, "IS_WINDOWS", True)


@pytest.mark.asyncio
async def test_codex_stop_tears_down_owned_process_without_interrupt_rpc(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnigent.runner.native import orchestration

    runner, captured = _make_runner()
    operations: list[str] = []

    async def interrupt(conv_id: str) -> Response:
        pytest.fail("Full stop must not depend on an interrupt RPC")

    async def teardown(conv_id: str) -> None:
        assert conv_id == "conv_cx"
        operations.append("app_server")

    async def terminals(conv_id: str, *, strict: bool = False) -> None:
        assert strict
        assert conv_id == "conv_cx"
        operations.append("terminals")

    monkeypatch.setattr(runner, "_codex_interrupt", interrupt)
    monkeypatch.setattr(runner, "_teardown_session_terminals", terminals)
    monkeypatch.setattr(orchestration, "teardown_codex_native_app_server", teardown)
    runner._defer_parent_wake_after_native_interrupt("conv_cx")
    resp = await runner.stop("codex-native", "conv_cx")
    assert resp is not None and resp.status_code == 204
    assert operations == ["app_server", "terminals"]
    assert captured["published"] == [("conv_cx", {"type": "session.status", "status": "idle"})]
    assert captured["wakes"] == [("conv_cx", "cancelled", None)]
    assert "conv_cx" not in runner._pending_interrupts
    assert "conv_cx" not in runner._pending_interrupt_timers


@pytest.mark.asyncio
async def test_codex_stop_without_bridge_still_tears_down(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnigent.runner.native import orchestration

    calls: list[str] = []

    async def teardown(conv_id: str) -> None:
        calls.append(conv_id)

    monkeypatch.setattr(orchestration, "teardown_codex_native_app_server", teardown)
    runner, captured = _make_runner()
    resp = await runner.stop("codex-native", "conv_idle")
    assert resp is not None and resp.status_code == 204
    assert calls == ["conv_idle"]
    assert captured["wakes"] == [("conv_idle", "cancelled", None)]


@pytest.mark.asyncio
async def test_codex_stop_failure_does_not_publish_idle_or_cancelled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnigent.runner.native import orchestration

    async def teardown(conv_id: str) -> None:
        raise RuntimeError("owned process could not stop")

    monkeypatch.setattr(orchestration, "teardown_codex_native_app_server", teardown)
    runner, captured = _make_runner()
    resp = await runner.stop("codex-native", "conv_cx")
    assert resp is not None and resp.status_code == 503
    assert captured["published"] == []
    assert captured["wakes"] == []


@pytest.mark.asyncio
async def test_codex_stop_terminal_failure_does_not_publish_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnigent.runner.native import orchestration

    async def teardown(conv_id: str) -> None:
        pass

    class BrokenResources(_FakeResourceRegistry):
        async def close_terminal(self, conv_id: str, terminal_id: str) -> bool:
            raise RuntimeError("terminal teardown failed")

    resources = BrokenResources()
    monkeypatch.setattr(
        resources.terminal_registry,
        "list_for_conversation",
        lambda conv_id: [SimpleNamespace(terminal_name="codex", session_key="main")],
    )
    monkeypatch.setattr(orchestration, "teardown_codex_native_app_server", teardown)
    runner, captured = _make_runner(resource_registry=resources)
    resp = await runner.stop("codex-native", "conv_cx")
    assert resp is not None and resp.status_code == 503
    assert captured["published"] == []
    assert captured["wakes"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("expected_close", [True, False])
async def test_required_codex_pane_exit_reaps_app_server_only_when_unexpected(
    monkeypatch: pytest.MonkeyPatch, expected_close: bool
) -> None:
    """A pane closed by a delivery timeout keeps its Codex app server; other exits reap it."""
    from omnigent.runner import app as runner_app
    from omnigent.runner import create_runner_app
    from omnigent.runner.app import _session_event_queues_ref
    from omnigent.runner.native import orchestration
    from omnigent.runner.resource_registry import TerminalExitEvent, TerminalLifecycle

    session_id = uuid.uuid4().hex
    teardown_calls: list[str] = []

    async def _record_teardown(conv_id: str) -> None:
        teardown_calls.append(conv_id)

    monkeypatch.setattr(runner_app, "_TERMINAL_EXIT_RELEASE_GRACE_S", 0.0)
    monkeypatch.setattr(runner_app, "_EXPECTED_CLOSE_RELEASE_GRACE_S", 0.0)
    monkeypatch.setattr(
        runner_app._native_runtime, "teardown_codex_native_app_server", _record_teardown
    )
    app_server = object()
    monkeypatch.setitem(orchestration._AUTO_CODEX_APP_SERVERS, session_id, app_server)
    app = create_runner_app(
        process_manager=_FakeProcessManager(_ScriptedHarnessClient([])),  # type: ignore[arg-type]
        server_client=NullServerClient(),  # type: ignore[arg-type]
    )
    publish_exit = app.state.session_resource_registry._terminal_exit_publisher
    assert callable(publish_exit)

    tasks_before = asyncio.all_tasks()
    try:
        publish_exit(
            TerminalExitEvent(
                session_id=session_id,
                terminal_id="terminal_codex_main",
                terminal_name="codex",
                session_key="main",
                lifecycle=TerminalLifecycle.REQUIRED,
                expected_close=expected_close,
            )
        )
        spawned = asyncio.all_tasks() - tasks_before
        await asyncio.wait(spawned, timeout=budget(5.0))
    finally:
        _session_event_queues_ref.pop(session_id, None)

    assert teardown_calls == ([] if expected_close else [session_id])
