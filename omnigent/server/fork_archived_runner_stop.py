"""Stop a runner that a message or reconnect relaunched for an already-archived session.

Archiving schedules the runner's teardown once; a later launch for the same archived
session (a message posted to it, a terminal opened on it) would otherwise keep that new
runner alive until its idle timeout. The teardown waits for the relaunch's own turn: a stop
scheduled at launch time would fire before the runner connects and fail the message.
"""

from __future__ import annotations

import asyncio
import functools
import logging
from collections.abc import Awaitable, Callable
from typing import Any

_logger = logging.getLogger(__name__)

# How long a relaunched runner may wait for its turn to start before it is stopped anyway.
_TURN_START_WAIT_S = 180.0
_POLL_S = 2.0
# custom-lint: disable-next=workspace-scoped-cache -- set of Task objects
_pending: set[asyncio.Task[None]] = set()


def wrap_launch_runner_on_host(
    original: Callable[..., Awaitable[Any]],
) -> Callable[..., Awaitable[Any]]:
    """Watch a successful launch for an archived session and stop its runner after the turn."""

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


async def _archived_row(session_id: str, conversation_store: Any) -> Any:
    activity = await asyncio.to_thread(conversation_store.get_session_activity, [session_id])
    row = activity.get(session_id)
    return row if row is not None and row.archived else None


async def stop_if_archived(
    session_id: str, conversation_store: Any, host_registry: Any
) -> asyncio.Task[None] | None:
    """Start watching *session_id* when it is archived; return the watcher task, if any."""
    try:
        row = await _archived_row(session_id, conversation_store)
    except Exception:  # noqa: BLE001 — the launch already succeeded; never fail it here
        _logger.warning("Could not check whether relaunched session %s is archived", session_id)
        return None
    if row is None:
        return None
    _logger.info(
        "Runner relaunched for archived session %s; stopping it after its turn", session_id
    )
    task = asyncio.create_task(_stop_after_turn(session_id, conversation_store, host_registry))
    _pending.add(task)
    task.add_done_callback(_pending.discard)
    return task


async def _stop_after_turn(session_id: str, conversation_store: Any, host_registry: Any) -> None:
    """Wait for the relaunch's turn to start, then hand over to the turn-aware archive stop."""
    from omnigent.server.routes._sessions import orchestration

    loop = asyncio.get_running_loop()
    deadline = loop.time() + _TURN_START_WAIT_S
    while loop.time() < deadline:
        await asyncio.sleep(_POLL_S)
        try:
            row = await _archived_row(session_id, conversation_store)
        except Exception:  # noqa: BLE001 — a failed read says nothing; keep waiting
            continue
        if row is None:
            return  # unarchived (Undo) or deleted: nothing to stop
        if orchestration._session_status_from_cache(session_id, row.live_status) == "running":
            break
    orchestration._spawn_archive_stop(
        session_id,
        conversation_store,
        orchestration.get_server_runner_router(),
        host_registry,
        after_turn=True,
    )
