"""A sub-agent that a harness started itself uses the connection of its session.

Claude's Agent tool, Codex, Copilot and ACP agents run such a sub-agent in their own process,
and the server mirrors it as a child session. Written to directly, the child can start a harness
of its own, which must be on the connection too. The child takes over what its parent has and
nothing else: under a parent without the connection, an enforcing project still refuses it.
"""

from __future__ import annotations

import asyncio
import functools
import logging
from itertools import batched
from typing import Any

from sqlalchemy import and_, select
from sqlalchemy.orm import aliased

from omnigent._fork.project_connection_launch import is_routed, server_enabled
from omnigent.db.db_models import SqlConversation, SqlConversationLabel, current_workspace_id
from omnigent.harness_plugins import is_parent_owned_subagent_labels
from omnigent.project_connections import (
    MANAGED_CONNECTION_LABEL_KEY,
    PROJECT_CONNECTION_LABEL_KEY,
    connection_owner,
)
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore

_logger = logging.getLogger(__name__)
_ID_PAGE = 500


def _take_over(conversation_store: Any, child: Any, parent: Any) -> bool:
    """Put *child* on the connection of *parent*, unless it belongs to someone else."""
    if (
        child is None
        or is_routed(child.labels)
        or connection_owner(conversation_store, child)
        != connection_owner(conversation_store, parent)
    ):
        return False
    routing = {
        key: parent.labels[key]
        for key in (PROJECT_CONNECTION_LABEL_KEY, MANAGED_CONNECTION_LABEL_KEY)
        if key in parent.labels
    }
    conversation_store.set_labels(child.id, routing)
    return True


def wrap_child_start(original: Any, _module: Any) -> Any:
    """Put the mirrored child on its parent's connection, also when its start is reported again."""

    @functools.wraps(original)
    async def start(
        parent_id: str, parent_conv: Any, body: Any, conversation_store: Any, **options: Any
    ) -> str:
        child_id: str = await original(parent_id, parent_conv, body, conversation_store, **options)
        if server_enabled() and is_routed(parent_conv.labels):

            def follow() -> None:
                child = conversation_store.get_conversation(child_id)
                _take_over(conversation_store, child, parent_conv)

            await asyncio.to_thread(follow)
        return child_id

    return start


def route_existing_children(conversation_store: Any) -> None:
    """Put mirrored children of an earlier version on their parents' connection, once per start.

    A failure is logged: the server starts, and such a child is refused as before.
    """
    if not server_enabled() or not isinstance(conversation_store, SqlAlchemyConversationStore):
        return
    try:
        # A child that gets the connection can be the parent of another one.
        while _route_one_level(conversation_store):
            pass
    except Exception:  # any store failure; it must not stop the server
        _logger.warning("could not put sub-agents on their session's connection", exc_info=True)


def _route_one_level(conversation_store: SqlAlchemyConversationStore) -> bool:
    """Route the mirrored children directly below a routed session; whether any was."""
    above, own = aliased(SqlConversationLabel), aliased(SqlConversationLabel)
    statement = (
        select(SqlConversation.id, above.conversation_id)
        .join(
            above,
            and_(
                above.workspace_id == SqlConversation.workspace_id,
                above.conversation_id == SqlConversation.parent_conversation_id,
                above.key == PROJECT_CONNECTION_LABEL_KEY,
            ),
        )
        .outerjoin(
            own,
            and_(
                own.workspace_id == SqlConversation.workspace_id,
                own.conversation_id == SqlConversation.id,
                own.key == PROJECT_CONNECTION_LABEL_KEY,
            ),
        )
        .where(SqlConversation.workspace_id == current_workspace_id(), own.key.is_(None))
    )
    with conversation_store._conv_session("select_unrouted_children_of_routed") as session:
        parent_of = dict(session.execute(statement).tuples().all())
    routed = False
    for batch in batched(parent_of, _ID_PAGE):
        children = conversation_store.get_conversations(list(batch))
        parents = conversation_store.get_conversations(list({parent_of[id_] for id_ in batch}))
        for child_id, child in children.items():
            parent = parents.get(parent_of[child_id])
            if parent is not None and is_parent_owned_subagent_labels(child.labels):
                routed |= _take_over(conversation_store, child, parent)
    return routed
