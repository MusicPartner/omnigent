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
import dataclasses
import functools
import logging
import re
from typing import TYPE_CHECKING, Any

from omnigent.errors import HarnessConfigurationError, OmnigentError
from omnigent.project_connections import (
    MANAGED_CONNECTION_LABEL_KEY,
    PROJECT_CONNECTION_LABEL_KEY,
    PROJECT_CONNECTION_NOTE_LABEL_KEY,
    connection_owner,
    split_routing_label,
)

if TYPE_CHECKING:
    from omnigent.managed_connections import ManagedConnections

_logger = logging.getLogger(__name__)
_KEY_REFUSED = "The gateway refused the key"
# The lines Claude Code and Codex start a 401 error with.
_VENDOR_401 = re.compile(
    r"\s*(?:(?:Please run /login\s*·\s*)?API Error:\s*401\b"
    r"|(?:gateway returned|unexpected status) 401\b"
    r"|Invalid API key\b"
    r"|Claude Code ended the turn with an API error \(authentication_failed\))"
)
_connections: ManagedConnections | None = None


def configure_key_refusal(connections: ManagedConnections | None) -> None:
    """The server's connections; ``None`` (the feature is off) writes no note."""
    global _connections
    _connections = connections


def _key_refused(code: str, message: str) -> bool:
    """Whether a turn's error says the gateway refused the key (HTTP 401).

    A failed turn's message can be the assistant's reply, so without a typed code
    only a vendor's own error line at its start counts.
    """
    from omnigent.inner.claude_sdk_executor import CLAUDE_AUTH_FAILED_CODE
    from omnigent.runner.launch_failure import _NATIVE_ERROR_HTTP_STATUS

    if code in ("codex_reauth_required", CLAUDE_AUTH_FAILED_CODE):
        status = _NATIVE_ERROR_HTTP_STATUS.search(message)
        if status is not None:
            return status.group(1) == "401"
        return re.search(r"\b403\b", message) is None
    # COPILOT_PROVIDER_API_KEY is an environment name in the vendor's error.
    return _VENDOR_401.match(message) is not None or "COPILOT_PROVIDER_API_KEY" in message


def _note_refused_key(
    connections: ManagedConnections, store: Any, session_id: str, error: Any
) -> None:
    """Write the note for a refused key; drop it when the next turn starts (*error* ``None``)."""
    if error is None:
        # Every turn start comes here, so only the note is read.
        notes = store.get_labels(session_id, (PROJECT_CONNECTION_NOTE_LABEL_KEY,))
        if notes.get(PROJECT_CONNECTION_NOTE_LABEL_KEY, "").startswith(_KEY_REFUSED):
            store.delete_label(session_id, PROJECT_CONNECTION_NOTE_LABEL_KEY)
        return
    if not _key_refused(error.code, error.message):
        return
    conversation = store.get_conversation(session_id)
    if conversation is None:
        return
    labels = conversation.labels
    # Another note would be lost: the next turn drops the refusal note.
    if not labels.get(PROJECT_CONNECTION_NOTE_LABEL_KEY, _KEY_REFUSED).startswith(_KEY_REFUSED):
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
    """Show a known refusal's own text, as upstream does for a turn without a terminal.

    ``client_message`` is written for the person; the rest of the error is for the log.
    """

    @functools.wraps(original)
    def payload(exc: BaseException, runtime_name: str, *, session_id: str) -> dict[str, str]:
        error: dict[str, str] = original(exc, runtime_name, session_id=session_id)
        # Only our errors: another library's ``title`` can be a class name or a method.
        title = getattr(exc, "title", None) if isinstance(exc, OmnigentError) else None
        if title:  # a heading of its own, instead of the one for the code
            error.setdefault("title", title)
        if not isinstance(exc, HarnessConfigurationError):
            return error
        return {**error, "message": f"{exc.client_message} Error ID: {error['error_id']}."}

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
            module.ErrorDetail(
                code=error.code, message=error.message, title=getattr(error, "title", None)
            ),
            conversation_store,
            owner_runner_id=conv.runner_id,
        )
        item_id: str = await original(
            session_id, conv, body, conversation_store, error, *args, **kwargs
        )
        return item_id

    return persist


def wrap_native_terminal_failure_from_runner_response(original: Any, _module: Any) -> Any:
    """Keep the runner's title, which upstream drops here."""

    @functools.wraps(original)
    def failure(resp: Any, *args: Any, **kwargs: Any) -> Any:
        outcome = original(resp, *args, **kwargs)
        try:
            title = resp.json()["error"]["title"]
        except (ValueError, KeyError, TypeError):
            return outcome
        titled = outcome.error.model_copy(update={"title": title})
        return dataclasses.replace(outcome, error=titled)

    return failure


def wrap_publish_error_event(original: Any, _module: Any) -> Any:
    """Send the title with the live error, so it does not wait for a reload.

    The live event's schema has no title, so it travels in the event's ``detail``.
    """

    @functools.wraps(original)
    def publish(session_id: str, error: Any) -> None:
        if not error.title:
            original(session_id, error)
            return
        from omnigent.runtime import session_stream
        from omnigent.server.schemas import ErrorEvent, RetryErrorDetail

        detail = RetryErrorDetail(
            code=error.code, message=error.message, detail={"title": error.title}
        )
        event = ErrorEvent(type="response.error", source=error.source, error=detail)
        session_stream.publish(session_id, event.model_dump())

    return publish
