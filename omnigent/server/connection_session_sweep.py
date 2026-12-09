"""Sessions running on a managed connection's key, and what a change does to them.

A harness gets its connection's key once, when it starts. When the key changes, or
the connection is deleted or unbound from the session's project, a running session
would keep using the old key. This module finds those sessions (their
``omnigent.managed_connection`` label) and ends their runner, so the next turn
launches a new one that fetches the current key, or is refused when none is left.

* A changed key restarts idle sessions; a session mid-turn finishes on its old key.
* A deleted or unbound connection stops every affected session whose project
  enforces it, with a note on the session; others restart without it.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from sqlalchemy import select

from omnigent.db.db_models import SqlConversationLabel, current_workspace_id
from omnigent.entities.conversation import Conversation
from omnigent.project_binding import PROJECT_CONNECTION_NOTE_LABEL_KEY
from omnigent.project_connections import (
    MANAGED_CONNECTION_LABEL_KEY,
    PROJECT_CONNECTION_LABEL_KEY,
    ProjectConnectionError,
    connections_from_config,
    split_routing_label,
)
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore

_logger = logging.getLogger(__name__)
_ID_PAGE = 500


class ConnectionChange(StrEnum):
    """What happened to a connection that sessions were using."""

    KEY_CHANGED = "key_changed"
    DELETED = "deleted"
    UNBOUND = "unbound"


_STOP_NOTES = {
    ConnectionChange.DELETED: (
        "The managed connection this session used was deleted, so the session was stopped. "
        "Bind another connection to its project to continue."
    ),
    ConnectionChange.UNBOUND: (
        "The managed connection this session used was removed from its project, so the "
        "session was stopped. Bind a connection to the project again to continue."
    ),
}


@dataclass(frozen=True)
class SweepResult:
    """How many sessions a connection change touched.

    :param affected: Sessions that used the connection.
    :param restarted: Idle sessions whose runner ended; the next turn starts fresh.
    :param stopped: Sessions stopped for good until the project binds a connection.
    :param kept_running: Sessions left on their old key (mid-turn, or no host runner to end).
    """

    affected: int = 0
    restarted: int = 0
    stopped: int = 0
    kept_running: int = 0

    def to_response(self) -> dict[str, int]:
        return {
            "affected": self.affected,
            "restarted": self.restarted,
            "stopped": self.stopped,
            "kept_running": self.kept_running,
        }


def session_ids_on_connection(
    conversation_store: object, connection_id: str, *, after: str | None = None
) -> list[str]:
    """One page of ids of sessions labelled with *connection_id*, in id order.

    Only the SQL conversation store carries the label rows; any other store has none.
    """
    if not isinstance(conversation_store, SqlAlchemyConversationStore):
        return []
    statement = select(SqlConversationLabel.conversation_id).where(
        SqlConversationLabel.workspace_id == current_workspace_id(),
        SqlConversationLabel.key == MANAGED_CONNECTION_LABEL_KEY,
        SqlConversationLabel.value == connection_id,
    )
    if after is not None:
        statement = statement.where(SqlConversationLabel.conversation_id > after)
    with conversation_store._conv_session("select_sessions_on_managed_connection") as session:
        return list(
            session.scalars(
                statement.order_by(SqlConversationLabel.conversation_id).limit(_ID_PAGE)
            )
        )


def sessions_on_connection(
    conversation_store: Any, connection_id: str, *, project_id: str | None = None
) -> list[Conversation]:
    """Every session using *connection_id*, optionally only those filed under *project_id*."""
    found: list[Conversation] = []
    after: str | None = None
    while True:
        ids = session_ids_on_connection(conversation_store, connection_id, after=after)
        if not ids:
            return found
        found.extend(
            conversation
            for conversation in conversation_store.get_conversations(ids).values()
            if project_id is None or conversation.project_id == project_id
        )
        if len(ids) < _ID_PAGE:
            return found
        after = ids[-1]


def _enforced(conversation: Conversation, project_store: Any, owner: str | None) -> bool:
    """Whether the session's project enforces the connection (true when unknown)."""
    if project_store is None or not conversation.project_id:
        return True
    project = project_store.get(conversation.project_id, user_id=owner)
    if project is None:
        return True
    family, _ = split_routing_label(conversation.labels.get(PROJECT_CONNECTION_LABEL_KEY))
    try:
        binding = connections_from_config(project.config).get(family or "")
    except ProjectConnectionError:
        return True
    return binding.enforce if binding is not None else True


async def _end_runner(conversation: Conversation, host_registry: Any) -> bool:
    """Stop the host runner behind *conversation*; ``False`` when it has none to stop."""
    if not (conversation.host_id and conversation.runner_id and host_registry):
        return False
    from omnigent.server.routes import sessions as sessions_facade

    return bool(
        await sessions_facade._stop_session_host_runner(
            conversation.id, conversation.host_id, conversation.runner_id, host_registry
        )
    )


async def apply_connection_change(
    change: ConnectionChange,
    *,
    conversation_store: Any,
    project_store: Any,
    host_registry: Any,
    connection_id: str,
    project_id: str | None = None,
    enforced: bool | None = None,
) -> SweepResult:
    """Restart or stop the sessions using *connection_id* after *change*.

    :param conversation_store: The session store.
    :param project_store: Resolves each project's ``enforce`` setting; ``None`` enforces.
    :param host_registry: Reaches the hosts whose runners to end; ``None`` ends none.
    :param connection_id: The managed connection that changed.
    :param project_id: For ``UNBOUND``, the project that dropped it; other projects'
        sessions keep running.
    :param enforced: Whether the dropped binding was enforced; ``None`` reads each
        session's project, which is how a deleted connection is handled.
    """
    sessions = await asyncio.to_thread(
        sessions_on_connection, conversation_store, connection_id, project_id=project_id
    )
    restarted = stopped = kept = 0
    for conversation in sessions:
        owner = await asyncio.to_thread(
            conversation_store.get_session_owner, conversation.id, owner_only=True
        )
        stop = change is not ConnectionChange.KEY_CHANGED and (
            enforced
            if enforced is not None
            else await asyncio.to_thread(_enforced, conversation, project_store, owner)
        )
        if not stop and conversation.live_status not in (None, "idle"):
            kept += 1
            continue
        if stop:
            await asyncio.to_thread(
                conversation_store.set_labels,
                conversation.id,
                {PROJECT_CONNECTION_NOTE_LABEL_KEY: _STOP_NOTES[change]},
            )
        try:
            ended = await _end_runner(conversation, host_registry)
        except Exception:
            _logger.warning(
                "Could not end the runner of session %s", conversation.id, exc_info=True
            )
            ended = False
        if not ended:
            kept += 1
        elif stop:
            stopped += 1
        else:
            restarted += 1
    return SweepResult(len(sessions), restarted, stopped, kept)
