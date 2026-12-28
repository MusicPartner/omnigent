"""The runner starts neither a terminal nor a worker for a harness Windows refuses."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from omnigent.native import windows_harness_gate as gate
from omnigent.onboarding import harness_install
from omnigent.runner import native
from omnigent.runner.native import orchestration
from omnigent.runtime.launch_contributions import worker_start_env
from tests.runner.conftest import _build_app_for_spec, _runner_client
from tests.runner.native_helpers import _harness_spec
from tests.runner.test_subagent_spawn_constraints import _parent_spec, _send_new_child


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
