"""A policy denied a new session's first message: say why, and remove the empty session."""

from __future__ import annotations

from collections.abc import Mapping

import click
import httpx

from omnigent.server_rejection import send_waiting_out_rate_limits

_DELETE_TIMEOUT = httpx.Timeout(30.0)


class MessageDenied(click.ClickException):
    """
    A policy denied the first message of the session this command just created.

    :param session_id: The new session, e.g. ``"conv_abc123"``.
    :param reason: The policy's reason, or ``None`` when it gave none.
    """

    def __init__(self, session_id: str, reason: str | None) -> None:
        self.session_id = session_id
        self.reason = reason
        super().__init__(
            f"Session {session_id} was created, but a policy denied its message"
            + (f": {reason}" if reason else ".")
        )

    def removed_message(self) -> str:
        """
        Return the error text for when the empty session was deleted.

        :returns: e.g. ``"A policy denied the first message: <reason>. The new
            session conv_abc123 was deleted."``
        """
        return (
            "A policy denied the first message"
            + (f": {self.reason}" if self.reason else "")
            + f". The new session {self.session_id} was deleted."
        )


def message_denied(session_id: str, ack: Mapping[str, object]) -> MessageDenied:
    """Return the error for a message acknowledgement that says ``denied``."""
    reason = ack.get("reason")
    return MessageDenied(session_id, reason if isinstance(reason, str) and reason else None)


def delete_session(client: httpx.Client, session_id: str) -> bool:
    """
    Delete the session this command just created, which has no other history.

    :param client: Authenticated client for the server.
    :param session_id: The new session, e.g. ``"conv_abc123"``.
    :returns: ``True`` when the server deleted it; ``False`` when it did not
        (the caller should then name the session so it can be cleaned up).
    """
    try:
        resp = send_waiting_out_rate_limits(
            lambda: client.delete(f"/v1/sessions/{session_id}", timeout=_DELETE_TIMEOUT)
        )
    except httpx.HTTPError:
        return False
    return resp.status_code < 400
