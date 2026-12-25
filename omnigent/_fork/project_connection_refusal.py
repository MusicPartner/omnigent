"""A refused project connection reaches the session, not only the runner log.

A native launch that cannot use its project's managed connection (the session
connection stores no key for the session's harness, the connection is gone) raises
:class:`ProjectConnectionError`, whose message is written for the person. The
runner's start-failure payload otherwise replaces it with a pointer to the
runner log, and the server's ensure path writes the failure as a transcript item
without the labels a session snapshot reads ``last_task_error`` from.

A gateway that refuses the key fails the turn with the harness vendor's sign-in
hint, so the session also gets a note naming the connection. Every harness's turn
failure is stored by one function, which is where the note is written.
"""

from __future__ import annotations

import asyncio
import functools
import logging
from typing import TYPE_CHECKING, Any

from omnigent.project_connections import (
    MANAGED_CONNECTION_LABEL_KEY,
    PROJECT_CONNECTION_LABEL_KEY,
    PROJECT_CONNECTION_NOTE_LABEL_KEY,
    ProjectConnectionError,
    connection_owner,
    split_routing_label,
)

if TYPE_CHECKING:
    from omnigent.managed_connections import ManagedConnections

_logger = logging.getLogger(__name__)
_KEY_REFUSED = "The gateway refused the key"
_connections: ManagedConnections | None = None


def configure_key_refusal(connections: ManagedConnections | None) -> None:
    """The server's connections; ``None`` (the feature is off) writes no note."""
    global _connections
    _connections = connections


def _key_refused(code: str, message: str) -> bool:
    """Whether a turn's error says the gateway refused the key (HTTP 401)."""
    from omnigent.inner.claude_sdk_executor import is_claude_auth_failure_text
    from omnigent.runner.launch_failure import _NATIVE_ERROR_HTTP_STATUS

    status = _NATIVE_ERROR_HTTP_STATUS.search(message)
    if status is not None:
        return status.group(1) == "401"
    lowered = message.lower()
    return (
        code == "codex_reauth_required"
        or "401 unauthorized" in lowered
        or "copilot_provider_api_key" in lowered
        or is_claude_auth_failure_text(message)
    )


def _note_refused_key(
    connections: ManagedConnections, store: Any, session_id: str, error: Any
) -> None:
    """Write the note for a refused key; drop it when the next turn starts (*error* ``None``)."""
    if error is not None and not _key_refused(error.code, error.message):
        return
    conversation = store.get_conversation(session_id)
    if conversation is None:
        return
    labels = conversation.labels
    if error is None:
        if labels.get(PROJECT_CONNECTION_NOTE_LABEL_KEY, "").startswith(_KEY_REFUSED):
            store.delete_label(session_id, PROJECT_CONNECTION_NOTE_LABEL_KEY)
        return
    connection_id = labels.get(MANAGED_CONNECTION_LABEL_KEY)
    connection = (
        connections.get(connection_id, user_id=connection_owner(store, conversation))
        if connection_id
        else None
    )
    if connection is None:
        return
    family, _ = split_routing_label(labels.get(PROJECT_CONNECTION_LABEL_KEY))
    # On a passthrough key the harness also signs in by itself, so the 401 may be that.
    own = " or your own sign-in" if family in connection.passthrough_families else ""
    who = "An administrator" if connection.shared else "Its owner"
    # The label holds 256 characters; a connection's name has at most 100.
    note = (
        f"{_KEY_REFUSED} of the project connection '{connection.name}'{own} (401). "
        f"{who} can change the key under Settings > Model connections."
    )
    store.set_labels(session_id, {PROJECT_CONNECTION_NOTE_LABEL_KEY: note})


def wrap_persist_session_status_error(original: Any, _module: Any) -> Any:
    """Keep the refused-key note in step with the session's stored turn failure."""

    @functools.wraps(original)
    async def persist(
        session_id: str, error: Any, conversation_store: Any, *args: Any, **kwargs: Any
    ) -> None:
        await original(session_id, error, conversation_store, *args, **kwargs)
        if _connections is None:
            return
        try:
            await asyncio.to_thread(
                _note_refused_key, _connections, conversation_store, session_id, error
            )
        except Exception:  # a note must not fail the status edge
            _logger.warning(
                "could not note the refused key of session %s", session_id, exc_info=True
            )

    return persist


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
