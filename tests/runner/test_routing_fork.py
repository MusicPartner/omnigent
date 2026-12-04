"""Fork-owned tests for the runner routing seam, kept out of the upstream test file."""

from __future__ import annotations

import httpx
import pytest

from omnigent.runner.transport_locator import LocalRunnerTransportLocator


@pytest.mark.asyncio
async def test_local_runner_transport_locator_returns_configured_client() -> None:
    """Env-selected local transports are usable by the router seam."""
    client = httpx.AsyncClient(base_url="http://127.0.0.1:7777")
    locator = LocalRunnerTransportLocator(client)
    assert client.is_closed is False
    try:
        assert locator.client_for_runner("runner_one") is client
        assert locator.client_for_runner("runner_two") is client
    finally:
        await locator.aclose()
    assert client.is_closed is True
