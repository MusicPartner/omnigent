"""Fork-owned tests for the runner routing seam, kept out of the upstream test file."""

from __future__ import annotations

import httpx
import pytest

from omnigent.runner.routing import RunnerRouter
from omnigent.runner.transport_locator import LocalRunnerTransportLocator
from omnigent.runner.transports.ws_tunnel.registry import TunnelRegistry
from tests.runner.test_routing import (
    _conversation,
    _ConversationStore,
    _FakeWebSocket,
    _hello,
)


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


class _FakeTransportLocator:
    """Transport locator test double."""

    def __init__(self) -> None:
        self.client = httpx.AsyncClient(base_url="http://runner-test")
        self.requested: list[str] = []
        self.closed = False

    def client_for_runner(self, runner_id: str) -> httpx.AsyncClient:
        """Record and return a stable client."""
        self.requested.append(runner_id)
        return self.client

    async def aclose(self) -> None:
        """Close the fake client."""
        self.closed = True
        await self.client.aclose()


@pytest.mark.asyncio
async def test_runner_router_uses_pinned_runner_when_multiple_online() -> None:
    """A pinned conversation keeps hard affinity with multiple runners online."""
    registry = TunnelRegistry()
    registry.register("runner_one", _FakeWebSocket(), _hello(harnesses=["codex"]))
    registry.register("runner_two", _FakeWebSocket(), _hello(harnesses=["codex"]))
    store = _ConversationStore({"conv_test": _conversation(runner_id="runner_two")})
    locator = _FakeTransportLocator()
    router = RunnerRouter(
        registry=registry,
        conversation_store=store,  # type: ignore[arg-type]
    )
    router._transport_locator = locator  # type: ignore[attr-defined]
    try:
        routed = router.client_for_conversation(conversation_id="conv_test", harness="codex")

        assert routed.runner_id == "runner_two"
        assert routed.client is locator.client
        assert locator.requested == ["runner_two"]
    finally:
        await router.aclose()

    assert locator.closed is True
