"""Codex-native stop leaf: confirmed teardown or a 503 with nothing published."""

from __future__ import annotations

import pytest

from omnigent.runner.native import orchestration
from omnigent.runner.native.windows_interrupt import codex_stop
from tests.runner.test_native_interrupt_runner import _make_runner


@pytest.mark.asyncio
async def test_codex_stop_leaf_reports_failed_teardown(monkeypatch: pytest.MonkeyPatch) -> None:
    async def teardown(conv_id: str) -> None:
        raise RuntimeError("owned process could not stop")

    monkeypatch.setattr(orchestration, "teardown_codex_native_app_server", teardown)
    runner, captured = _make_runner()
    response = await codex_stop(runner, "conv_cx")
    assert response.status_code == 503
    assert captured["published"] == []


@pytest.mark.asyncio
async def test_codex_stop_leaf_confirms_teardown(monkeypatch: pytest.MonkeyPatch) -> None:
    async def teardown(conv_id: str) -> None:
        return None

    monkeypatch.setattr(orchestration, "teardown_codex_native_app_server", teardown)
    runner, captured = _make_runner()
    response = await codex_stop(runner, "conv_cx")
    assert response.status_code == 204
    assert captured["wakes"] == [("conv_cx", "cancelled", None)]
