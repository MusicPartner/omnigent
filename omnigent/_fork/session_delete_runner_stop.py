"""Deleting a session stops its host runner once no session is left on it."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

_logger = logging.getLogger(__name__)


async def stop_runner_left_without_sessions(
    runner_id: str | None,
    host_id: str | None,
    deleted_id: str,
    *,
    conversation_store: Any,
    host_registry: Any,
) -> None:
    """
    Stop a host runner once the delete removed the last session bound to it.

    The runner-side delete only reaches a runner that is connected, and a
    runner draining on its primary session misses a session it hosts for
    others (a side chat or sub-agent), or one deleted while it was still
    connecting. The host stop is best-effort; the runner's idle timeout
    remains the backstop.

    :param runner_id: Runner the deleted session was bound to, or ``None``.
    :param host_id: Host that launched the runner, or ``None`` when unknown.
    :param deleted_id: The session just deleted, e.g. ``"conv_abc123"``.
    :param conversation_store: Store used to look for sessions still bound.
    :param host_registry: Live host tunnels, or ``None`` when not wired.
    """
    if runner_id is None or host_id is None or host_registry is None:
        return
    try:
        remaining = await asyncio.to_thread(
            conversation_store.list_runner_session_statuses, runner_id, limit=1
        )
    except Exception:
        _logger.warning("Cannot check sessions left on runner %s", runner_id, exc_info=True)
        return
    if remaining:
        return
    from omnigent.server.routes import sessions as _facade

    await _facade._stop_session_host_runner(deleted_id, host_id, runner_id, host_registry)
