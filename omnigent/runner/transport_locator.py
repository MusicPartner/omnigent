"""Runner transport locator abstractions.

The server talks to runners through an ``httpx.AsyncClient``. Today that client
uses the WebSocket tunnel registry; this seam keeps that decision in one place
so Windows-specific runner transports can be added without changing every
server route that forwards to a runner.
"""

from __future__ import annotations

from typing import Any, Protocol

import httpx


class RunnerTransportLocator(Protocol):
    """Factory/cache for clients that can reach a runner."""

    def client_for_runner(self, runner_id: str) -> httpx.AsyncClient:
        """
        Return a client that routes requests to *runner_id*.

        :param runner_id: Runner UUID, e.g. ``"runner_0123456789abcdef"``.
        :returns: ``httpx.AsyncClient`` pointed at the selected runner transport.
        """

    async def aclose(self) -> None:
        """Close any cached transport clients."""


class LocalRunnerTransportLocator:
    """Runner transport locator backed by one configured local transport."""

    def __init__(self, client: httpx.AsyncClient) -> None:
        """Create a locator that returns *client* for every pinned runner."""
        self._client = client

    def client_for_runner(self, runner_id: str) -> httpx.AsyncClient:
        """Return the configured local runner client for *runner_id*."""
        del runner_id
        return self._client

    async def aclose(self) -> None:
        """Close the configured local runner client."""
        await self._client.aclose()


def wrap_client_for_runner(upstream_client_for_runner: Any) -> Any:
    """Wrap ``RunnerRouter._client_for_runner`` to prefer a configured transport locator.

    Without a configured locator the router keeps its own WebSocket-tunnel client cache.

    :param upstream_client_for_runner: The upstream method.
    """

    def _client_for_runner(self: Any, runner_id: str) -> httpx.AsyncClient:
        locator: RunnerTransportLocator | None = getattr(self, "_transport_locator", None)
        if locator is None:
            return upstream_client_for_runner(self, runner_id)
        return locator.client_for_runner(runner_id)

    return _client_for_runner


def wrap_aclose(upstream_aclose: Any) -> Any:
    """Wrap ``RunnerRouter.aclose`` to also close clients owned by the locator.

    :param upstream_aclose: The upstream method.
    """

    async def aclose(self: Any) -> None:
        """Close cached runner clients and any clients owned by the locator."""
        await upstream_aclose(self)
        locator = getattr(self, "_transport_locator", None)
        if locator is not None:
            await locator.aclose()

    return aclose
