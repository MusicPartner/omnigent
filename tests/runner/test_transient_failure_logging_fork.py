"""Transient runner transport failures log one line, not a traceback."""

from __future__ import annotations

import logging
from typing import Any

import httpx
import pytest

from omnigent.runner.app import create_runner_app
from omnigent.runner.session_history import build_session_history
from tests.runner.conftest import (
    _FakeProcessManager,
    _runner_client,
    _ScriptedHarnessClient,
)
from tests.runner.helpers import NullServerClient


class _TimingOutInterruptHarnessClient(_ScriptedHarnessClient):
    """Harness whose interrupt POST times out, as when it already stopped the turn."""

    def __init__(self, error: Exception) -> None:
        super().__init__([])
        self._error = error

    async def post(self, url: str, *, json: dict[str, Any], timeout: Any = None) -> Any:
        raise self._error


async def _forward_interrupt(error: Exception) -> None:
    conv = "conv_interrupt_logging"
    app = create_runner_app(
        process_manager=_FakeProcessManager(_TimingOutInterruptHarnessClient(error)),  # type: ignore[arg-type]
        server_client=NullServerClient(),  # type: ignore[arg-type]
    )
    async with _runner_client(app):
        app.state.active_turns[conv] = None
        await app.state.resync_turn_state(conv, "verdict_delivery_channel_dead")


@pytest.mark.asyncio
async def test_interrupt_forward_timeout_is_one_info_line(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="omnigent.runner.app")

    await _forward_interrupt(httpx.ReadTimeout("slow"))

    records = [r for r in caplog.records if "Interrupt forward" in r.getMessage()]
    assert [r.levelno for r in records] == [logging.INFO]
    assert records[0].exc_info is None


@pytest.mark.asyncio
async def test_interrupt_forward_other_failure_stays_a_warning_with_traceback(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="omnigent.runner.app")

    await _forward_interrupt(httpx.ConnectError("harness gone"))

    records = [r for r in caplog.records if "Interrupt forward" in r.getMessage()]
    assert [r.levelno for r in records] == [logging.WARNING]
    assert records[0].exc_info is not None


class _FailingServerClient:
    def __init__(self, error: Exception) -> None:
        self._error = error

    async def get(self, *args: Any, **kwargs: Any) -> Any:
        raise self._error


async def _seed_last_item(error: Exception) -> None:
    history = build_session_history(
        _background_tasks=set(),
        _last_server_item_id={},
        _persist_cancellation_items=None,  # type: ignore[arg-type]
        _session_histories={},
        _session_spec_cache={},
        server_client=_FailingServerClient(error),  # type: ignore[arg-type]
    )
    await history.seed_last_server_item_id("conv_seed_logging")


@pytest.mark.asyncio
async def test_last_item_seed_transport_error_logs_without_traceback(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.WARNING, logger="omnigent.runner.session_history")

    await _seed_last_item(httpx.ReadError("tunnel dropped"))

    records = [r for r in caplog.records if "Last-item seed failed" in r.getMessage()]
    assert len(records) == 1
    assert records[0].levelno == logging.WARNING
    assert not records[0].exc_info


@pytest.mark.asyncio
async def test_last_item_seed_other_failure_keeps_traceback(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.WARNING, logger="omnigent.runner.session_history")

    await _seed_last_item(ValueError("bad json"))

    records = [r for r in caplog.records if "Last-item seed failed" in r.getMessage()]
    assert len(records) == 1
    assert records[0].exc_info is not None
