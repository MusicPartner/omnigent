"""The runner sends its login only to this account's local server.

When the local server is away, another Windows account can listen on its port. The runner's
tunnel and its HTTP callbacks both carry the login, so each new connection to the server
recorded in the pidfile first looks at who listens. Other servers are reached as before.
"""

from __future__ import annotations

import asyncio
import functools
import sys
from collections.abc import Callable
from typing import Any

import httpx


def wrap_targets_recorded_local_server(
    original: Callable[[str], bool], module: Any
) -> Callable[[str], bool]:
    """Answer on Windows too, where *original* says that no owner can be read."""

    @functools.wraps(original)
    def _targets_recorded_local_server(server_url: str) -> bool:
        if sys.platform != "win32":
            return original(server_url)
        if not module._is_loopback_url(server_url):
            return False
        from omnigent.host.local_server import local_url_is_recorded_server

        return local_url_is_recorded_server(server_url)

    return _targets_recorded_local_server


@functools.cache
def checks_listener(server_url: str) -> bool:
    """Decide once, while the server that started this runner is known to run.

    A stopped server's pidfile is removed, which is when another account can take the port.
    """
    from omnigent.runner.transports.ws_tunnel import serve

    return serve._targets_recorded_local_server(server_url)


async def _refuse_foreign_listener(server_url: str, event: str, _info: Any) -> None:
    """httpcore trace: look at the listener before a new connection, not on an open one."""
    if event != "connection.connect_tcp.started":
        return
    from omnigent.runner.transports.ws_tunnel import serve

    if await asyncio.to_thread(serve._local_listener_is_foreign, server_url):
        raise httpx.ConnectError(
            f"The listener at {server_url} is not verifiably this user's local Omnigent server."
        )


def wrap_async_auth_flow(original: Callable[..., Any]) -> Callable[..., Any]:
    """Look at the listener before the callback's login leaves the runner."""

    @functools.wraps(original)
    def async_auth_flow(self: Any, request: httpx.Request) -> Any:
        url = self._server_url
        if sys.platform == "win32" and url and checks_listener(url):
            request.extensions["trace"] = functools.partial(_refuse_foreign_listener, url)
        return original(self, request)

    return async_auth_flow
