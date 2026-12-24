"""Retire a runner that finished its turn on a superseded connection or key."""

from functools import wraps
from typing import Any

from omnigent._fork.patches import Patch, register


def _rotate_before_dispatch(original: Any, module: Any) -> Any:
    @wraps(original)
    async def wake(*, session_id, conv, app_state, conversation_store, **kwargs):
        import asyncio

        from omnigent.server.connection_session_sweep import (
            RESTING_STATUSES,
            STALE_RUNNER_LABEL,
            _end_runner,
        )

        if await original(
            session_id=session_id,
            conv=conv,
            app_state=app_state,
            conversation_store=conversation_store,
            **kwargs,
        ):
            return True
        stale = conv.labels.get(STALE_RUNNER_LABEL)
        if not stale:
            return False
        if stale == conv.runner_id:
            status = module._session_status_cache.get(session_id, conv.live_status)
            if status not in RESTING_STATUSES:
                module._logger.info(
                    "session %s keeps its runner on a superseded connection: status %s",
                    session_id,
                    status,
                )
                return False
            # Unpin first so even a reconnecting tunnel cannot take the next turn.
            try:
                await asyncio.to_thread(
                    conversation_store.clear_runner_id, session_id, expected_binding=conv
                )
            except ValueError:
                return True  # Another dispatch replaced the binding. Reload it.
            await _end_runner(conv, app_state.host_registry)
        await asyncio.to_thread(
            conversation_store.replace_label_if,
            session_id,
            STALE_RUNNER_LABEL,
            expected=stale,
            value=None,
        )
        return stale == conv.runner_id

    return wake


register(
    Patch(
        "omnigent.server.routes.sessions.routes_events",
        "_maybe_wake_stale_resumable_managed_sandbox",
        _rotate_before_dispatch,
        "186df9d2ab1b89c3",
        "Relaunch idle sessions that finished a turn on an old managed key.",
    )
)
