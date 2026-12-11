"""Fork-owned native terminal start error tests."""

from __future__ import annotations

import logging

import pytest

from omnigent.runner.native import orchestration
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
