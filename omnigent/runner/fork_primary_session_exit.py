"""Shut a runner down once the server deletes its primary session.

Without this a deleted session's runner idles for the full idle timeout (an hour), holding
its memory and, on Windows, its working directory, so the session's worktree or folder
cannot be removed. The runner runs ``_entry`` as ``__main__``, which the patch registry
cannot reach, so the hook wraps the ASGI app the entry point hands to ``serve_tunnel``.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import re
from collections.abc import Callable
from typing import Any

from omnigent.debug_logging import runner_primary_session_id

_logger = logging.getLogger(__name__)

_SESSION_PATH = re.compile(r"^/v1/sessions/([^/]+)/?$")
_SESSION_PREFIX = re.compile(r"^/v1/sessions/([^/]+)")
# Archive stops the runner through the host right after deleting the session on it; that
# intentional stop must win, so the runner drains on its own only if it is still up later.
DRAIN_GRACE_SECONDS = 30.0


def _canonical(session_id: str | None) -> str:
    return (session_id or "").replace("-", "").lower()


def is_primary_session_delete(method: str, path: str, status_code: int) -> bool:
    """Whether a request deleted this runner's primary session."""
    if method != "DELETE" or not 200 <= status_code < 300:
        return False
    match = _SESSION_PATH.match(path)
    primary = runner_primary_session_id()
    return bool(match and primary and _canonical(match.group(1)) == _canonical(primary))


class _PrimaryDeleteWatcher:
    """ASGI app wrapper that drains the tunnel after the primary session's delete.

    A runner can also serve the primary's forks and side chats; it keeps running while
    any session it served is not deleted yet (the server stops it after the last delete).
    """

    def __init__(self, app: Any, shutdown_event: asyncio.Event, grace_seconds: float) -> None:
        self._app = app
        self._shutdown_event = shutdown_event
        self._grace_seconds = grace_seconds
        self._drain_task: asyncio.Task[None] | None = None
        self._served: set[str] = set()
        self._deleted: set[str] = set()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._app, name)

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope.get("type") == "http" and (
            served := _SESSION_PREFIX.match(scope.get("path", ""))
        ):
            self._served.add(_canonical(served.group(1)))
        if scope.get("type") != "http" or scope.get("method") != "DELETE":
            await self._app(scope, receive, send)
            return
        status: list[int] = []

        async def note_status(message: Any) -> None:
            if message.get("type") == "http.response.start":
                status.append(int(message.get("status", 0)))
            await send(message)

        await self._app(scope, receive, note_status)
        path, code = scope.get("path", ""), status[0] if status else 0
        if (match := _SESSION_PATH.match(path)) and 200 <= code < 300:
            self._deleted.add(_canonical(match.group(1)))
        primary = _canonical(runner_primary_session_id())
        if primary in self._deleted and self._served <= self._deleted and self._drain_task is None:
            self._drain_task = asyncio.create_task(self._drain_later())

    async def _drain_later(self) -> None:
        await asyncio.sleep(self._grace_seconds)
        _logger.info(
            "runner primary session deleted; shutting down",
            extra={"session_id": runner_primary_session_id()},
        )
        self._shutdown_event.set()


def wrap_serve_tunnel(
    original: Callable[..., Any], *, grace_seconds: float = DRAIN_GRACE_SECONDS
) -> Callable[..., Any]:
    """Return ``serve_tunnel`` whose app drains the runner after its primary session's delete."""

    @functools.wraps(original)
    async def serve_tunnel(app: Any, *args: Any, **kwargs: Any) -> Any:
        shutdown_event = kwargs.get("shutdown_event")
        if shutdown_event is not None and runner_primary_session_id():
            app = _PrimaryDeleteWatcher(app, shutdown_event, grace_seconds)
        return await original(app, *args, **kwargs)

    return serve_tunnel
