"""Runner native auto-launch refuses harnesses the Windows gate rejects."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from omnigent.native import windows_harness_gate as gate
from omnigent.runner.native import orchestration


def test_launch_native_terminal_fails_start_with_gate_reason(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(gate, "IS_WINDOWS", True)
    adapter_calls: list[Any] = []

    async def adapter(ctx: Any) -> None:
        adapter_calls.append(ctx)

    monkeypatch.setattr(orchestration, "resolve_hook", lambda *_a, **_k: adapter)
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
