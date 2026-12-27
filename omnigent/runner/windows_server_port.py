"""The runner sends its login only to this account's local server.

When the local server is away, another Windows account can listen on its port. The runner's
tunnel and its HTTP callbacks both carry the login, so each new connection to the server
recorded in the pidfile first looks at who listens. Other servers are reached as before.
"""

from __future__ import annotations

import asyncio
import errno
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


def wrap_local_listener_is_foreign(original: Callable[[str], bool]) -> Callable[[str], bool]:
    """Say that the server is not running, instead of calling a free port someone else's."""

    @functools.wraps(original)
    def _local_listener_is_foreign(server_url: str) -> bool:
        foreign = original(server_url)
        if foreign and sys.platform == "win32":
            from omnigent.host import local_server, windows_local_server

            if windows_local_server.nothing_listens(local_server, server_url):
                raise ConnectionRefusedError(
                    errno.ECONNREFUSED, f"the local Omnigent server at {server_url} is not running"
                )
        return foreign

    return _local_listener_is_foreign


async def _refuse_foreign_listener(server_url: str, event: str, info: Any) -> None:
    """httpcore trace: look at the listener around a new connection, not on an open one.

    Before it, because the port may be free, and after it, before anything is sent, because
    another account may have taken the port in between.
    """
    if event not in ("connection.connect_tcp.started", "connection.connect_tcp.complete"):
        return
    from omnigent.runner.transports.ws_tunnel import serve

    refusal: str | None = None
    try:
        if await asyncio.to_thread(serve._local_listener_is_foreign, server_url):
            refusal = (
                f"the listener at {server_url} is not verifiably this user's local Omnigent server"
            )
    except ConnectionRefusedError as exc:
        refusal = exc.strerror
    if refusal is not None:
        if event.endswith("complete"):
            await info["return_value"].aclose()
        raise httpx.ConnectError(refusal)


def wrap_async_auth_flow(original: Callable[..., Any]) -> Callable[..., Any]:
    """Look at the listener before the callback's login leaves the runner."""

    @functools.wraps(original)
    def async_auth_flow(self: Any, request: httpx.Request) -> Any:
        url = self._server_url
        if sys.platform == "win32" and url and checks_listener(url):
            request.extensions["trace"] = functools.partial(_refuse_foreign_listener, url)
        return original(self, request)

    return async_auth_flow
