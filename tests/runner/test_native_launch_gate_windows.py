"""The runner starts neither a terminal nor a worker for a harness Windows refuses."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest

from omnigent.native import windows_harness_gate as gate
from omnigent.onboarding import harness_install
from omnigent.runner import native
from omnigent.runner.native import orchestration
from omnigent.runner.tool_dispatch import execute_tool
from omnigent.runtime.launch_contributions import worker_start_env
from omnigent.terminals import TerminalRegistry
from tests.runner.conftest import (
    _build_app_for_spec,
    _drain_session_event_queue,
    _runner_client,
)
from tests.runner.helpers import make_test_terminal_instance
from tests.runner.native_helpers import _harness_spec
from tests.runner.test_subagent_spawn_constraints import (
    _CHILD_SESSION,
    _PARENT_SESSION,
    _clean_subagent_state,  # noqa: F401 - autouse: helper records do not outlive a test
    _parent_spec,
    _send_new_child,
)

_AGENT = "880b5afda28ad55ff74cbeb9b5fc67fb"


def test_launch_native_terminal_fails_start_with_gate_reason(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(gate, "IS_WINDOWS", True)
    adapter_calls: list[Any] = []

    async def adapter(ctx: Any) -> None:
        adapter_calls.append(ctx)

    monkeypatch.setattr(native, "_launch_cursor", adapter)
    errors: list[Any] = []
    monkeypatch.setattr(
        orchestration,
        "_publish_native_terminal_start_error",
        lambda publish, session_id, name, exc: errors.append(exc),
    )
    ctx = type(
        "Ctx",
        (),
        {
            "session_id": "s1",
            "resource_registry": type("R", (), {"terminal_registry": None})(),
            "publish_event": lambda *_a, **_k: None,
            "agent_spec": None,
        },
    )()
    result = asyncio.run(
        orchestration._launch_native_terminal("cursor-native", ctx, ensure_locks={})
    )
    assert result is False
    assert adapter_calls == []
    assert len(errors) == 1
    assert "cursor" in str(errors[0]).lower()


def _ensure(terminal_name: str) -> Any:
    registry = SimpleNamespace(get_terminal_resource=AsyncMock(return_value=None))
    ctx: Any = SimpleNamespace(session_id="s1", resource_registry=registry)
    return asyncio.run(orchestration._ensure_native_terminal(terminal_name, ctx, ensure_locks={}))


@pytest.mark.parametrize("base", sorted(gate.WINDOWS_REFUSED_TERMINALS))
def test_a_reattach_answers_with_the_gate_reason(
    monkeypatch: pytest.MonkeyPatch, base: str
) -> None:
    adapter = AsyncMock()
    monkeypatch.setattr(native, f"_launch_{base}", adapter)
    monkeypatch.setattr(gate, "IS_WINDOWS", True)
    response = _ensure(base)
    assert response.status_code == 412
    message = json.loads(response.body)["error"]["message"]
    assert message.startswith(str(gate.harness_unavailable_reason(f"{base}-native")))
    adapter.assert_not_awaited()


@pytest.mark.parametrize(("terminal_name", "windows"), [("cursor", False), ("claude", True)])
def test_a_reattach_starts_a_terminal_the_gate_allows(
    monkeypatch: pytest.MonkeyPatch, terminal_name: str, windows: bool
) -> None:
    adapter = AsyncMock(side_effect=RuntimeError("started"))
    monkeypatch.setattr(native, f"_launch_{terminal_name}", adapter)
    monkeypatch.setattr(gate, "IS_WINDOWS", windows)
    assert _ensure(terminal_name).status_code == 500
    adapter.assert_awaited_once()


@pytest.mark.parametrize("harness", ["pi", "qwen"])
def test_a_refused_worker_does_not_start_in_a_running_session(
    monkeypatch: pytest.MonkeyPatch, harness: str
) -> None:
    async def start_session() -> tuple[Any, Any]:
        app, manager = await _build_app_for_spec(_harness_spec(harness))
        async with _runner_client(app) as client:
            body = {"session_id": "conv_1", "agent_id": "880b5afda28ad55ff74cbeb9b5fc67fb"}
            return await client.post("/v1/sessions", json=body), manager

    monkeypatch.setattr(gate, "IS_WINDOWS", True)
    response, manager = asyncio.run(start_session())

    assert response.status_code == 412
    assert response.json()["error"]["message"] == gate.harness_unavailable_reason(harness)
    assert manager.get_client_calls == []


async def _send_and_wait(app: Any, client: httpx.AsyncClient, session_id: str) -> None:
    body = {
        "type": "message",
        "role": "user",
        "agent_id": _AGENT,
        "model": "x",
        "content": [{"type": "input_text", "text": "hi"}],
    }
    response = await client.post(f"/v1/sessions/{session_id}/events", json=body)
    assert response.status_code == 202, response.text
    turn = app.state.active_turns.get(session_id)
    if turn is not None:
        await asyncio.wait_for(turn, timeout=5)


@pytest.mark.parametrize("start_first", [True, False])
@pytest.mark.parametrize("harness", ["pi", "qwen"])
def test_a_message_to_a_refused_harness_is_answered_with_the_reason(
    monkeypatch: pytest.MonkeyPatch, harness: str, start_first: bool
) -> None:
    """The server forwards a message also when the runner refused the session start."""

    async def send() -> tuple[list[dict[str, Any]], Any]:
        app, manager = await _build_app_for_spec(_harness_spec(harness))
        async with _runner_client(app) as client:
            if start_first:
                await client.post(
                    "/v1/sessions", json={"session_id": "conv_1", "agent_id": _AGENT}
                )
            await _send_and_wait(app, client, "conv_1")
        return _drain_session_event_queue(app.state.session_event_queues.get("conv_1")), manager

    monkeypatch.setattr(gate, "IS_WINDOWS", True)
    events, manager = asyncio.run(send())

    [failed] = [event for event in events if event.get("status") == "failed"]
    assert str(gate.harness_unavailable_reason(harness)) in failed["error"]["message"]
    assert manager.get_client_calls == []


def test_clear_in_an_opencode_terminal_answers_with_the_reason(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async def clear() -> httpx.Response:
        terminals = TerminalRegistry()
        terminal = make_test_terminal_instance("opencode", "main", tmp_path)
        terminals._by_conversation["conv_1"] = {("opencode", "main"): terminal}
        app, _manager = await _build_app_for_spec(
            _harness_spec("opencode-native"), terminal_registry=terminals
        )
        async with _runner_client(app) as client:
            await client.post("/v1/sessions", json={"session_id": "conv_1", "agent_id": _AGENT})
            return await client.post("/v1/sessions/conv_1/events", json={"type": "clear"})

    monkeypatch.setattr(gate, "IS_WINDOWS", True)
    response = asyncio.run(clear())

    assert response.status_code == 503
    assert response.json()["error"] == "opencode_native_clear_failed"
    reason = str(gate.harness_unavailable_reason("opencode-native"))
    assert response.json()["detail"].startswith(reason)


def test_a_parent_agent_reads_why_an_existing_helper_no_longer_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A helper of an older session skips the check that a new one gets."""

    async def send() -> dict[str, Any]:
        app, _manager = await _build_app_for_spec(_harness_spec("pi"))
        inbox: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        async with _runner_client(app) as runner:

            async def server(request: httpx.Request) -> httpx.Response:
                if request.url.path.endswith("/child_sessions"):
                    return httpx.Response(200, json={"data": [{"id": _CHILD_SESSION}]})
                if request.url.path == f"/v1/sessions/{_CHILD_SESSION}/events":
                    await _send_and_wait(app, runner, _CHILD_SESSION)
                return httpx.Response(200, json={"id": _PARENT_SESSION, "agent_id": _AGENT})

            async with httpx.AsyncClient(
                transport=httpx.MockTransport(server), base_url="http://server"
            ) as server_client:
                output = await execute_tool(
                    tool_name="sys_session_send",
                    arguments=json.dumps({"agent": "worker", "title": "review", "args": "go on"}),
                    server_client=server_client,
                    conversation_id=_PARENT_SESSION,
                    agent_spec=_parent_spec("pi"),
                    session_inbox=inbox,
                )
        assert json.loads(output)["conversation_id"] == _CHILD_SESSION
        return inbox.get_nowait()

    monkeypatch.setattr(gate, "IS_WINDOWS", True)
    delivered = asyncio.run(send())

    assert delivered["status"] == "failed"
    assert str(gate.harness_unavailable_reason("pi")) in delivered["output"]


@pytest.mark.parametrize(("harness", "windows"), [("pi", False), ("qwen", False), ("goose", True)])
def test_a_worker_the_gate_allows_starts_with_an_unchanged_environment(
    monkeypatch: pytest.MonkeyPatch, harness: str, windows: bool
) -> None:
    monkeypatch.setattr(gate, "IS_WINDOWS", windows)

    assert worker_start_env("conv_1", harness, {"PATH": "/bin"}, {}) == {"PATH": "/bin"}


@pytest.mark.parametrize("harness", ["pi", "pi-native", "qwen", "opencode-native"])
def test_a_parent_agent_reads_why_its_sub_agent_cannot_start(
    monkeypatch: pytest.MonkeyPatch, harness: str
) -> None:
    """The CLI can be installed: the reason comes before the probe."""
    monkeypatch.setattr(harness_install, "harness_cli_installed", lambda *_a, **_k: True)
    monkeypatch.setattr(gate, "IS_WINDOWS", True)
    writes: list[Any] = []

    output = asyncio.run(
        _send_new_child(
            spec=_parent_spec(harness),
            args={"agent": "worker", "title": "review", "args": {"input": "review the diff"}},
            writes=writes,
        )
    )

    assert output.startswith("Error:")
    assert str(gate.harness_unavailable_reason(harness)) in output
    assert writes == []
