"""A refused project connection reaches the session, not only the runner log.

A native launch that cannot use its project's managed connection (the session
connection stores no key for the session's harness, the connection is gone) raises
:class:`ProjectConnectionError`, whose message is written for the person. The
runner's start-failure payload otherwise replaces it with a pointer to the
runner log, and the server's ensure path writes the failure as a transcript item
without the labels a session snapshot reads ``last_task_error`` from.
"""

from __future__ import annotations

import functools
from typing import Any

from omnigent.project_connections import ProjectConnectionError


def wrap_native_terminal_start_error_payload(original: Any, _module: Any) -> Any:
    """Show a connection refusal's own message as the start failure's message."""

    @functools.wraps(original)
    def payload(exc: BaseException, runtime_name: str, *, session_id: str) -> dict[str, str]:
        error: dict[str, str] = original(exc, runtime_name, session_id=session_id)
        if not isinstance(exc, ProjectConnectionError):
            return error
        return {**error, "message": f"{exc.message} Error ID: {error['error_id']}."}

    return payload


def wrap_persist_native_terminal_failure(original: Any, module: Any) -> Any:
    """Keep a native terminal start failure as the session's ``last_task_error``."""

    @functools.wraps(original)
    async def persist(
        session_id: str,
        conv: Any,
        body: Any,
        conversation_store: Any,
        error: Any,
        *args: Any,
        **kwargs: Any,
    ) -> str:
        # Before the failed status is published: a reload on that edge reads the labels.
        await module._persist_session_status_error_labels(
            session_id,
            module.ErrorDetail(code=error.code, message=error.message),
            conversation_store,
            owner_runner_id=conv.runner_id,
        )
        item_id: str = await original(
            session_id, conv, body, conversation_store, error, *args, **kwargs
        )
        return item_id

    return persist
