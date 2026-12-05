"""Stop a runner that a message or reconnect relaunched for an already-archived session.

Archiving schedules the runner's teardown once; a later launch for the same archived
session (a message posted to it, a terminal opened on it) would otherwise keep that new
runner alive until its idle timeout.
"""

from __future__ import annotations

import asyncio
import functools
import logging
from collections.abc import Awaitable, Callable
from typing import Any

_logger = logging.getLogger(__name__)


def wrap_launch_runner_on_host(
    original: Callable[..., Awaitable[Any]],
) -> Callable[..., Awaitable[Any]]:
    """Schedule the archive teardown after a successful launch for an archived session."""

    @functools.wraps(original)
    async def _launch_runner_on_host(
        conv: Any, conversation_store: Any, host_registry: Any, host_conn: Any, **kwargs: Any
    ) -> Any:
        attempt = await original(conv, conversation_store, host_registry, host_conn, **kwargs)
        if attempt.error_code is None:
            from omnigent.server.managed_hosts import is_move_claim

            if not is_move_claim(attempt.runner_id):
                await stop_if_archived(conv.id, conversation_store, host_registry)
        return attempt

    return _launch_runner_on_host


async def stop_if_archived(session_id: str, conversation_store: Any, host_registry: Any) -> None:
    """Schedule upstream's deferred archive teardown when *session_id* is archived."""
    from omnigent.server.routes._sessions import orchestration

    try:
        activity = await asyncio.to_thread(conversation_store.get_session_activity, [session_id])
    except Exception:  # noqa: BLE001 — the launch already succeeded; never fail it here
        _logger.warning("Could not check whether relaunched session %s is archived", session_id)
        return
    row = activity.get(session_id)
    if row is None or not row.archived:
        return
    _logger.info("Runner relaunched for archived session %s; scheduling its teardown", session_id)
    orchestration._spawn_archive_stop(
        session_id,
        conversation_store,
        orchestration.get_server_runner_router(),
        host_registry,
        after_turn=await orchestration._turn_may_be_running(session_id, row, conversation_store),
    )
