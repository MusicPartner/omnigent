"""A session filed under another project follows that project's connection.

An enforcing project refuses an unrouted session, moved or imported, before anything is written.
After the move the session's connection is rebound; the new one takes effect when
its harness next starts.
"""

from __future__ import annotations

import asyncio
import functools
from collections.abc import Iterable, Mapping
from typing import Any

from omnigent._fork.project_connection_launch import server_enabled
from omnigent._fork.project_connection_smart_routing import refuse_smart_routing
from omnigent.project_binding import rebind_session_project, refuse_move_into_enforcing_project
from omnigent.project_connections import (
    MANAGED_CONNECTION_LABEL_KEY,
    PROJECT_CONNECTION_LABEL_KEY,
    connections_enabled,
)
from omnigent.server.connection_session_sweep import managed_sessions_under, replace_at_next_turn


def refuse_unrouted_move(
    request: Any, members: Iterable[Any], new_config: Mapping[str, Any] | None
) -> None:
    """Refuse filing unrouted sessions under a project that enforces a connection.

    An unrouted session would keep its own credentials in an enforcing project. One with
    Smart Routing would send its prompts outside the project's connection.

    :param request: The request, for the server's ``project_connections`` flag.
    :param members: The sessions being moved (a session's family).
    :param new_config: The target project's ``config``.
    :raises ProjectConnectionError: When a member is unrouted or uses Smart Routing, and the
        project enforces.
    """
    if not connections_enabled(request):
        return
    for member in members:
        refuse_move_into_enforcing_project(
            routing_label_value=member.labels.get(PROJECT_CONNECTION_LABEL_KEY),
            new_config=new_config,
        )
        refuse_smart_routing(member, new_config)


def wrap_import_project_resolution(original: Any, _module: Any) -> Any:
    """Refuse importing a session into an enforcing project: it is unrouted, as in a move."""

    @functools.wraps(original)
    async def resolve(**kwargs: Any) -> Any:
        resolved = await original(**kwargs)
        if server_enabled() and resolved.project is not None:
            refuse_move_into_enforcing_project(
                routing_label_value=None, new_config=resolved.project.config
            )
        return resolved

    return resolve


async def move_session(
    request: Any,
    conversation_store: Any,
    project_store: Any,
    session_id: str,
    user_id: str | None,
    project_id: str | None,
) -> bool:
    """File a session's family, and rebind each member and its sub-agents to the connection.

    :param request: The request, for the server's ``project_connections`` flag.
    :param user_id: The person moving the session.
    :param project_id: The project to file it in; empty or ``None`` unfiles it.
    :returns: Whether the session was found and filed.
    """
    enabled = connections_enabled(request)
    members = (
        await asyncio.to_thread(conversation_store.get_session_family, session_id)
        if enabled
        else []
    )
    filed: bool = await asyncio.to_thread(
        conversation_store.set_conversation_project, session_id, project_id or None
    )
    for member in members if filed else []:
        moved = {member.id: member}
        for conversation in await asyncio.to_thread(
            managed_sessions_under, conversation_store, [member.id]
        ):
            moved.setdefault(conversation.id, conversation)
        for conversation in moved.values():
            await asyncio.to_thread(
                rebind_session_project,
                conversation_store,
                project_store,
                session_id=conversation.id,
                user_id=user_id,
                new_project_id=project_id or None,
            )
            if (
                member.project_id != (project_id or None)
                and MANAGED_CONNECTION_LABEL_KEY in conversation.labels
            ):
                # Its harness still holds the previous project's key and usage tag.
                await replace_at_next_turn(conversation, conversation_store)
    return filed
