"""Fork-owned native terminal start error tests."""

from __future__ import annotations

import json
import logging

import pytest

from omnigent.errors import ErrorCode, OmnigentError
from omnigent.runner.native import orchestration
from tests.runner.test_app_sessions_native_workflow_init import (
    _ensure_ctx,
    _FakeEnsureRegistry,
    _terminal_view,
)
from tests.runner.test_native_terminal_start_error_payload import (  # noqa: F401
    _supported_terminal_backend,
)


@pytest.mark.asyncio
@pytest.mark.parametrize("ensure", [False, True], ids=["startup", "reattach"])
async def test_a_refused_project_connection_logs_one_warning_without_a_stack(
    caplog: pytest.LogCaptureFixture, ensure: bool
) -> None:
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from omnigent.project_connections import ProjectConnectionError

    registry = SimpleNamespace(
        terminal_registry=None,
        get_terminal_resource=AsyncMock(return_value=None),
        create_terminal=AsyncMock(),
    )
    ctx = orchestration.NativeLaunchContext("refused-session", registry, lambda *_: None)
    refusal = ProjectConnectionError("The connection is not allowed on this host")

    async def refuse(_ctx: object) -> object:
        raise refusal

    with caplog.at_level(logging.WARNING, logger=orchestration._logger.name):
        if ensure:
            await orchestration._ensure_native_terminal(
                "codex", ctx, ensure_locks={}, build_context=refuse
            )
        else:
            await orchestration._launch_native_terminal(
                "codex-native",
                ctx,
                ensure_locks={},
                build_context=refuse,
                pre_launch=AsyncMock(
                    return_value=orchestration.PreLaunchResult(needs_terminal=True)
                ),
            )

    assert [record.levelno for record in caplog.records] == [logging.WARNING]
    assert not caplog.records[0].exc_info
    assert "not allowed on this host" in caplog.records[0].getMessage()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("outcome", "status"),
    [
        (None, 200),
        (ImportError("Native codex requires the 'codex' CLI on PATH."), 500),
        (OmnigentError("workspace gone", code=ErrorCode.WORKSPACE_MISSING), 410),
        (OmnigentError("rate limited by the server.", code=ErrorCode.RATE_LIMITED), 429),
    ],
    ids=["created", "builder-error", "workspace-missing", "rate-limited"],
)
async def test_reattaching_a_terminal_answers_with_the_cause(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    outcome: Exception | None,
    status: int,
) -> None:
    """Upstream's cases use Goose, which has no terminal on Windows."""

    async def launch(_ctx: object) -> object:
        if outcome is not None:
            raise outcome
        return _terminal_view("auto-created")

    monkeypatch.setattr("omnigent.runner.native._launch_codex", launch)
    with caplog.at_level(logging.INFO, logger="omnigent.runner.app"):
        response = await orchestration._ensure_native_terminal(
            "codex", _ensure_ctx(_FakeEnsureRegistry(existing=None)), ensure_locks={}
        )

    assert response is not None and response.status_code == status
    body = json.loads(bytes(response.body))
    if status == 200:
        assert body["name"] == "auto-created"
    elif status == 500:
        assert "(ImportError)" in body["error"]["message"]
        assert "requires the 'codex' CLI" not in body["error"]["message"]
    else:
        assert body["error"]["code"] == outcome.code
        assert all(record.exc_info is None for record in caplog.records)
