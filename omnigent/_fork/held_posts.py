"""Posts of a runner that wait out the server's "too many requests" together.

The limit counts all requests of a runner, so one answer 429 holds back every post made here:
``Retry-After`` is the least wait, and the backoff grows until a post is accepted.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping
from typing import TYPE_CHECKING, Any

from omnigent.util.http_retry import RateLimitGate

if TYPE_CHECKING:
    import httpx

_logger = logging.getLogger(__name__)
_sleep = asyncio.sleep

_gate = RateLimitGate()
# Posts of a turn that the limit outlasted, by session and kind.
_waiting: dict[tuple[str, str], asyncio.Task[None]] = {}


def held_s() -> float:
    """Seconds until the next post may go out."""
    return _gate.remaining_s()


def is_limited(response: httpx.Response) -> bool:
    """Whether the server took nothing because of its limit; then every post waits."""
    if response.status_code != 429:
        return False
    held = held_s() > 0
    wait_s = _gate.record_rate_limit(response)
    if not held:
        _logger.warning("the server takes no more requests now; posting again in %.0f s", wait_s)
    return True


async def post_held(send: Callable[[], Awaitable[httpx.Response]]) -> httpx.Response:
    """Send once the limit is over, and again after each 429; return any other answer."""
    while True:
        while (wait_s := held_s()) > 0:
            await _sleep(wait_s)
        response = await send()
        if not is_limited(response):
            if response.status_code < 400:
                _gate.reset()
            return response


def server_client(module: Any, connection: Mapping[str, Any]) -> Any:
    """Open a client for *connection*, what the forwarder *module* was started with."""
    from omnigent.cli_auth import open_server_client

    return open_server_client(
        connection["base_url"],
        headers=connection["headers"],
        auth=connection.get("auth"),
        timeout=module._POST_TIMEOUT_S,
    )


class HeldClient:
    """A client whose posts wait out the limit, for code that takes a client."""

    def __init__(self, client: httpx.AsyncClient) -> None:
        self._client = client

    async def post(self, *args: Any, **kwargs: Any) -> httpx.Response:
        return await post_held(lambda: self._client.post(*args, **kwargs))


def drop_waiting(session_id: str, kind: str) -> None:
    """Take back a post of :func:`post_latest` that waits, when it is not true any more."""
    if (post := _waiting.pop((session_id, kind), None)) is not None:
        post.cancel()


async def post_latest(
    session_id: str,
    kind: str,
    send: Callable[[], Awaitable[httpx.Response]],
    *,
    budget_s: float,
) -> None:
    """Send what a turn reports, and hold the turn for *budget_s* at most.

    After that the post waits in the background, until a newer one of its *kind* replaces it.
    A failure is logged and never raised into the turn.
    """
    import httpx

    key = (session_id, kind)

    async def post() -> None:
        try:
            (await post_held(send)).raise_for_status()
        except (httpx.HTTPError, RuntimeError) as exc:  # a closed client only loses the post
            _logger.warning("%s of session %s was not stored: %s", kind, session_id, exc)
        finally:
            if _waiting.get(key) is task:
                del _waiting[key]

    if (older := _waiting.get(key)) is not None:
        older.cancel()
    task = _waiting[key] = asyncio.create_task(post())
    await asyncio.wait({task}, timeout=budget_s)
