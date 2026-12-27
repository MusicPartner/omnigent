"""The runner starts no terminal for a harness the Windows gate rejects."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from omnigent.native import windows_harness_gate as gate
from omnigent.runner import native
from omnigent.runner.native import orchestration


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


@pytest.mark.parametrize("base", sorted(gate.PSMUX_UNVERIFIED_LOAD_BUFFER_HARNESSES))
def test_a_reattach_answers_with_the_gate_reason(
    monkeypatch: pytest.MonkeyPatch, base: str
) -> None:
    adapter = AsyncMock()
    monkeypatch.setattr(native, f"_launch_{base}", adapter)
    monkeypatch.setattr(gate, "IS_WINDOWS", True)
    response = _ensure(base)
    assert response.status_code == 412
    message = json.loads(response.body)["error"]["message"]
    assert f"{base.title()} terminal is not available on Windows" in message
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
