"""Sessions running on a managed connection's key, and what a change does to them.

A harness gets its connection's key once, when it starts. When the key changes, or
the connection is deleted or unbound from the session's project, a running session
would keep using the old key. This module finds those sessions (their
``omnigent.managed_connection`` label) and ends their runner, so the next turn
launches a new one that fetches the current key, or is refused when none is left.

* A changed key restarts idle sessions; a session mid-turn finishes on its old key.
* A runner that keeps running (mid-turn, or its host is offline) is marked, and the
  session's next turn starts a new one.
* A deleted or unbound connection stops every affected session whose project
  enforces it; others restart without it and its model. Both get a note on the session.
* A project that swaps the connection for another managed one relabels its sessions to
  the new connection and restarts the idle ones.
* A project that binds a managed connection again takes its waiting sessions along.
* A project that starts to enforce a connection marks its terminal sessions without
  one: the next turn starts a new runner, whose start is refused.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from enum import StrEnum
from itertools import batched
from typing import Any

from sqlalchemy import and_, or_, select

from omnigent._wrapper_labels import WRAPPER_LABEL_KEY
from omnigent.db.db_models import (
    SqlConversation,
    SqlConversationLabel,
    SqlConversationMetadata,
    current_workspace_id,
)
from omnigent.entities.conversation import Conversation
from omnigent.harness_plugins import is_parent_owned_subagent_labels
from omnigent.native.native_coding_agents import native_coding_agent_for_wrapper_label
from omnigent.project_binding import rebind_session_project
from omnigent.project_connections import (
    MANAGED_CONNECTION_LABEL_KEY,
    PROJECT_CONNECTION_LABEL_KEY,
    PROJECT_CONNECTION_NOTE_LABEL_KEY,
    ProjectConnectionError,
    connection_owner,
    connections_from_config,
    harness_family,
    session_project_id,
    split_routing_label,
)
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore

_logger = logging.getLogger(__name__)
_ID_PAGE = 500
_STOPS_AT_ONCE = 10  # a host that does not answer holds each one for seconds
STALE_RUNNER_LABEL = "omnigent.connection_stale_runner"
#: Statuses of a session with no turn in progress; a turn that failed is over.
RESTING_STATUSES = (None, "idle", "failed")


class ConnectionChange(StrEnum):
    """What happened to a connection that sessions were using."""

    KEY_CHANGED = "key_changed"
    DELETED = "deleted"
    UNBOUND = "unbound"
    REPLACED = "replaced"
    PROJECT_DELETED = "project_deleted"


#: Changes that remove a session's connection, and what a session that is not stopped
#: is told: it restarts on the host's own login, so it loses both routing labels.
_DROPPED = {
    ConnectionChange.DELETED: "The connection this session used was deleted",
    ConnectionChange.UNBOUND: "The connection this session used was removed from its project",
    ConnectionChange.PROJECT_DELETED: "The project this session belonged to was deleted",
}

_STOP_NOTES = {
    ConnectionChange.PROJECT_DELETED: (
        "The project this session belonged to was deleted, so the session was stopped. "
        "Move it to a project with a connection, or start a new session, to continue."
    ),
    ConnectionChange.DELETED: (
        "The connection this session used was deleted, so the session was stopped. "
        "Choose another connection in the project's settings to continue."
    ),
    ConnectionChange.UNBOUND: (
        "The connection this session used was removed from its project, so the session was "
        "stopped. Choose a connection in the project's settings to continue."
    ),
    ConnectionChange.REPLACED: (
        "The connection this session used was replaced in its project by one the session can't "
        "switch to, so the session was stopped. Start a new session to use the new connection."
    ),
}


@dataclass(frozen=True)
class SweepResult:
    """How many sessions a connection change touched.

    :param affected: Sessions that used the connection.
    :param restarted: Idle sessions whose runner ended; the next turn starts fresh.
    :param stopped: Sessions stopped for good until the project binds a connection.
    :param kept_running: Sessions left on their old key (mid-turn, or no host runner to end).
    :param relabelled: Sessions moved to the connection that replaced theirs; also counted
        in ``restarted`` or ``kept_running``.
    """

    affected: int = 0
    restarted: int = 0
    stopped: int = 0
    kept_running: int = 0
    relabelled: int = 0

    def __add__(self, other: SweepResult) -> SweepResult:
        return SweepResult(
            self.affected + other.affected,
            self.restarted + other.restarted,
            self.stopped + other.stopped,
            self.kept_running + other.kept_running,
            self.relabelled + other.relabelled,
        )

    def to_response(self) -> dict[str, int]:
        response = {
            "affected": self.affected,
            "restarted": self.restarted,
            "stopped": self.stopped,
            "kept_running": self.kept_running,
        }
        if self.relabelled:
            response["relabelled"] = self.relabelled
        return response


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
    """Every session using *connection_id*, optionally only those of *project_id*."""
    found: list[Conversation] = []
    after: str | None = None
    while True:
        ids = session_ids_on_connection(conversation_store, connection_id, after=after)
        if not ids:
            return found
        found.extend(
            conversation
            for conversation in conversation_store.get_conversations(ids).values()
            if project_id is None
            or session_project_id(conversation_store, conversation) == project_id
        )
        if len(ids) < _ID_PAGE:
            return found
        after = ids[-1]


def managed_sessions_under(conversation_store: Any, session_ids: list[str]) -> list[Conversation]:
    """*session_ids* and their sub-agents, those with a managed connection's label."""
    return _sessions_under(conversation_store, session_ids, MANAGED_CONNECTION_LABEL_KEY)


def _sessions_under(
    conversation_store: Any, session_ids: list[str], label_key: str
) -> list[Conversation]:
    """*session_ids* and their sub-agents, those with a label named *label_key*."""
    if not isinstance(conversation_store, SqlAlchemyConversationStore):
        return []
    found: list[Conversation] = []
    for batch in batched(session_ids, _ID_PAGE):
        with conversation_store._conv_session("select_managed_sessions_under") as session:
            ids = list(
                session.scalars(
                    select(SqlConversationLabel.conversation_id)
                    .join(
                        SqlConversation,
                        and_(
                            SqlConversation.workspace_id == SqlConversationLabel.workspace_id,
                            SqlConversation.id == SqlConversationLabel.conversation_id,
                        ),
                    )
                    .where(
                        SqlConversationLabel.workspace_id == current_workspace_id(),
                        SqlConversationLabel.key == label_key,
                        or_(
                            SqlConversation.id.in_(batch),
                            SqlConversation.root_conversation_id.in_(batch),
                        ),
                    )
                )
            )
        found.extend(conversation_store.get_conversations(ids).values())
    return found


def _sessions_in_project(
    conversation_store: Any, project_id: str, label_key: str
) -> list[Conversation]:
    """Sessions of *project_id*, sub-agents included, with a label named *label_key*."""
    if not isinstance(conversation_store, SqlAlchemyConversationStore):
        return []
    with conversation_store._session("select_project_session_ids") as session:
        filed = list(
            session.scalars(
                select(SqlConversationMetadata.id).where(
                    SqlConversationMetadata.workspace_id == current_workspace_id(),
                    SqlConversationMetadata.project_id == project_id,
                )
            )
        )
    return _sessions_under(conversation_store, filed, label_key)


async def rebind_waiting_sessions(
    conversation_store: Any, project_store: Any, project_id: str, family: str
) -> None:
    """Move the project's sessions of *family* to the managed connection it now binds.

    They kept the label of a connection the project had dropped, and could not start.
    """
    for conversation in await asyncio.to_thread(
        _sessions_in_project, conversation_store, project_id, MANAGED_CONNECTION_LABEL_KEY
    ):
        routing = conversation.labels.get(PROJECT_CONNECTION_LABEL_KEY)
        if split_routing_label(routing)[0] != family:
            continue
        outcome = await asyncio.to_thread(
            rebind_session_project,
            conversation_store,
            project_store,
            session_id=conversation.id,
            user_id=await asyncio.to_thread(connection_owner, conversation_store, conversation),
            new_project_id=project_id,
        )
        if outcome is not None and outcome.managed_connection_id is not None:
            await replace_at_next_turn(conversation, conversation_store)


async def replace_sessions_without_connection(
    conversation_store: Any, project_id: str, family: str
) -> None:
    """Mark the project's terminal sessions of *family* that run without its connection.

    They started before the project enforced it and run on the host's own login. A terminal
    start checks the project, so a new runner at the next turn ends that.
    """
    for conversation in await asyncio.to_thread(
        _sessions_in_project, conversation_store, project_id, WRAPPER_LABEL_KEY
    ):
        labels = conversation.labels
        agent = native_coding_agent_for_wrapper_label(labels[WRAPPER_LABEL_KEY])
        routed, _ = split_routing_label(labels.get(PROJECT_CONNECTION_LABEL_KEY))
        if agent is not None and harness_family(agent.harness) == family != routed:
            await replace_at_next_turn(conversation, conversation_store)


def _enforced(
    conversation: Conversation, conversation_store: Any, project_store: Any, owner: str | None
) -> bool:
    """Whether the session's project enforces the connection (true when unknown)."""
    project_id = session_project_id(conversation_store, conversation)
    if project_store is None or not project_id:
        return True
    project = project_store.get(project_id, user_id=owner)
    if project is None:
        return True
    family, _ = split_routing_label(conversation.labels.get(PROJECT_CONNECTION_LABEL_KEY))
    try:
        binding = connections_from_config(project.config).get(family or "")
    except ProjectConnectionError:
        return True
    return binding.enforce if binding is not None else True


def _clear_routing(
    conversation_store: Any, conversation: Conversation, change: ConnectionChange
) -> None:
    """Put the session on the host's own login, and say so on it.

    Its model was picked from the connection's list, so it goes too.
    """
    for key in (MANAGED_CONNECTION_LABEL_KEY, PROJECT_CONNECTION_LABEL_KEY):
        if key in conversation.labels:
            conversation_store.delete_label(conversation.id, key)
    # The note stays on the session, so it must still be true after the next turn.
    note = f"{_DROPPED[change]}, so from its next turn on it uses the sign-in of its host."
    if conversation.model_override:
        conversation_store.update_conversation(conversation.id, _unset_model_override=True)
        note = f"{note} Its model choice was cleared."
    conversation_store.set_labels(conversation.id, {PROJECT_CONNECTION_NOTE_LABEL_KEY: note})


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


def _rests(conversation: Conversation) -> bool:
    from omnigent.server.routes._sessions.common import _session_status_cache

    status = _session_status_cache.get(conversation.id, conversation.live_status)
    return status in RESTING_STATUSES


async def runner_rests(conversation: Conversation, conversation_store: Any) -> bool:
    """Whether *conversation* and its sub-agents in the same runner have no turn in progress.

    A root reads idle while a sub-agent in its runner still works.
    """
    bound = (
        await asyncio.to_thread(
            conversation_store.list_conversations_by_runner_id,
            conversation.runner_id,
            label_keys=(),
        )
        if conversation.runner_id
        else []
    )
    tree = [
        each for each in bound if each.root_conversation_id == conversation.root_conversation_id
    ]
    return all(_rests(each) for each in (conversation, *tree))


async def replace_at_next_turn(conversation: Conversation, conversation_store: Any) -> None:
    """Mark the runner behind *conversation*, so the next turn starts a new one.

    A sub-agent without a host binding runs in its root's runner, so the root is marked.
    """
    if not conversation.host_id and conversation.parent_conversation_id:
        root = await asyncio.to_thread(
            conversation_store.get_conversation, conversation.root_conversation_id
        )
        conversation = root or conversation
    if conversation.host_id and conversation.runner_id:
        await asyncio.to_thread(
            conversation_store.set_labels,
            conversation.id,
            {STALE_RUNNER_LABEL: conversation.runner_id},
        )


async def apply_connection_change(
    change: ConnectionChange,
    *,
    conversation_store: Any,
    project_store: Any,
    host_registry: Any,
    connection_id: str,
    project_id: str | None = None,
    family: str | None = None,
    enforced: bool | None = None,
    sessions: list[Conversation] | None = None,
) -> SweepResult:
    """Restart or stop the sessions using *connection_id* after *change*.

    :param conversation_store: The session store.
    :param project_store: Resolves each project's ``enforce`` setting; ``None`` enforces.
    :param host_registry: Reaches the hosts whose runners to end; ``None`` ends none.
    :param connection_id: The managed connection that changed.
    :param project_id: For ``UNBOUND`` and ``REPLACED``, the project that dropped it;
        other projects' sessions keep running.
    :param family: The family whose binding or key changed; sessions routed for another
        family of the same connection are left alone. ``None`` covers all.
    :param enforced: Whether the dropped binding was enforced; ``None`` reads each
        session's project, which is how a deleted connection is handled.
    :param sessions: The sessions read earlier, for a caller whose change unfiles them
        before the sweep runs; ``None`` reads them now.

    For ``REPLACED`` the project's stored config already holds the new binding; a
    session moves to its managed connection, and is stopped when it cannot.
    """
    if sessions is None:
        sessions = await asyncio.to_thread(
            sessions_on_connection, conversation_store, connection_id, project_id=project_id
        )
    affected = restarted = stopped = kept = relabelled = 0
    key_changed = change is ConnectionChange.KEY_CHANGED
    reads_project = change is ConnectionChange.REPLACED or (not key_changed and enforced is None)
    ending: dict[asyncio.Task[bool], bool] = {}  # and whether the session is stopped for good

    async def end(conversation: Conversation, stop: bool) -> bool:
        try:
            ended = await _end_runner(conversation, host_registry)
        except Exception:
            _logger.warning(
                "Could not end the runner of session %s", conversation.id, exc_info=True
            )
            ended = False
        if stop and ended:
            # A stop that failed leaves no note: the session was not stopped.
            await asyncio.to_thread(
                conversation_store.set_labels,
                conversation.id,
                {PROJECT_CONNECTION_NOTE_LABEL_KEY: _STOP_NOTES[change]},
            )
        if not ended:
            await replace_at_next_turn(conversation, conversation_store)
        return ended

    try:
        for conversation in sessions:
            if family is not None:
                session_family, _ = split_routing_label(
                    conversation.labels.get(PROJECT_CONNECTION_LABEL_KEY)
                )
                if session_family not in (None, family):
                    continue
            # A finished sub-agent of the harness runs nothing: only its session is counted.
            counts = not (
                is_parent_owned_subagent_labels(conversation.labels)
                and not conversation.host_id
                and _rests(conversation)
            )
            if (
                key_changed
                and conversation.archived
                and not (conversation.host_id and conversation.runner_id)
            ):
                # No runner of its own holds the old key; one started later fetches the new key.
                affected += counts
                kept += counts
                continue
            owner = (
                await asyncio.to_thread(connection_owner, conversation_store, conversation)
                if reads_project
                else None
            )
            moved = False
            if change is ConnectionChange.REPLACED:
                outcome = await asyncio.to_thread(
                    rebind_session_project,
                    conversation_store,
                    project_store,
                    session_id=conversation.id,
                    user_id=owner,
                    new_project_id=project_id,
                )
                if (
                    outcome is not None
                    and outcome.note is None
                    and not outcome.managed_connection_id
                ):
                    continue  # another family's binding still uses this connection
                moved = outcome is not None and outcome.managed_connection_id is not None
            affected += counts
            stop = (
                not moved
                and not key_changed
                and (
                    enforced
                    if enforced is not None
                    else await asyncio.to_thread(
                        _enforced, conversation, conversation_store, project_store, owner
                    )
                )
            )
            relabelled += moved and counts
            running = [task for task in ending if not task.done()]
            if len(running) >= _STOPS_AT_ONCE:
                await asyncio.wait(running, return_when=asyncio.FIRST_COMPLETED)
            # A turn or a model change may have happened since the sessions were listed.
            current = await asyncio.to_thread(conversation_store.get_conversation, conversation.id)
            if current is not None:
                conversation = current
            if not stop and change in _DROPPED:
                await asyncio.to_thread(_clear_routing, conversation_store, conversation, change)
            if not counts or (
                not stop and not await runner_rests(conversation, conversation_store)
            ):
                await replace_at_next_turn(conversation, conversation_store)
                kept += counts
                continue
            ending[asyncio.create_task(end(conversation, stop))] = stop
            await asyncio.sleep(0)  # the host is told before the next session is read
    finally:
        if ending:
            await asyncio.wait(ending)
    for task, stop in ending.items():
        if not task.result():
            kept += 1
        elif stop:
            stopped += 1
        else:
            restarted += 1
    return SweepResult(affected, restarted, stopped, kept, relabelled)
