"""Fork feature: whose an agent row is that hosts added, since all people share the row.

A host may change such a row only for its owner, so the row must be that person's alone. The
row does not say whose it is; the hosts that have the agent and what uses it do. ``None`` among
the people means that somebody's use was found, but not whose.
"""

from __future__ import annotations

import json
from itertools import batched
from typing import Any

from sqlalchemy import select

from omnigent.db.db_models import (
    SqlConversation,
    SqlHost,
    SqlProject,
    SqlProjectIdentity,
    SqlScheduledTask,
    SqlSessionPermission,
    current_workspace_id,
)
from omnigent.server.auth import LEVEL_OWNER


def host_owners(host_store: Any, slug: str) -> set[str | None]:
    """Return whose stored hosts have the ACP agent *slug*, connected or not.

    A host that never said which agents it has may have it, so its owner counts.
    """
    key = json.dumps(f"acp:{slug}")
    # What a host reported is compressed, so it cannot be searched in SQL.
    query = select(SqlHost.user_id, SqlHost.configured_harnesses).where(
        SqlHost.workspace_id == current_workspace_id()
    )
    with host_store._session("select_agent_host_owners") as session:
        return {
            owner
            for owner, reported in session.execute(query)
            if reported is None or key in reported
        }


def agent_users(conversation_store: Any, agent_id: str) -> set[str | None]:
    """Return whose chats, schedules, project roles and project defaults use *agent_id*."""
    workspace = current_workspace_id()
    # Chats can be in a database of their own. A sub-agent's chat belongs to its root's owner.
    with conversation_store._conv_session("select_agent_chats") as session:
        roots = session.scalars(
            select(SqlConversation.root_conversation_id)
            .where(SqlConversation.workspace_id == workspace, SqlConversation.agent_id == agent_id)
            .distinct()
        ).all()
    users: set[str | None] = set()
    with conversation_store._session("select_agent_users") as session:
        for chats in batched(roots, 500):
            grants = session.execute(
                select(SqlSessionPermission.conversation_id, SqlSessionPermission.user_id).where(
                    SqlSessionPermission.workspace_id == workspace,
                    SqlSessionPermission.conversation_id.in_(chats),
                    SqlSessionPermission.level >= LEVEL_OWNER,
                )
            ).all()
            users.update(user for _, user in grants)
            if set(chats) - {chat for chat, _ in grants}:
                users.add(None)
        users.update(
            session.scalars(
                select(SqlScheduledTask.user_id).where(
                    SqlScheduledTask.workspace_id == workspace,
                    SqlScheduledTask.agent_id == agent_id,
                )
            )
        )
        role_projects = set(
            session.scalars(
                select(SqlProjectIdentity.project_id).where(
                    SqlProjectIdentity.workspace_id == workspace,
                    SqlProjectIdentity.agent_id == agent_id,
                )
            )
        )
        # A project's settings are compressed too.
        projects = session.execute(
            select(SqlProject.id, SqlProject.user_id, SqlProject.config).where(
                SqlProject.workspace_id == workspace
            )
        )
        users.update(
            user
            for project_id, user, config in projects
            if project_id in role_projects or agent_id in (config or "")
        )
    return users
