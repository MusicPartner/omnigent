"""A session filed under another project follows that project's connection.

An enforcing project refuses an unrouted session before anything is written.
After the move the session's connection is rebound; the new launch args take
effect when its harness next starts, and only for a compatible connection.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterable, Mapping
from typing import Any

from omnigent.project_binding import rebind_session_project, refuse_move_into_enforcing_project
from omnigent.project_connections import PROJECT_CONNECTION_LABEL_KEY, connections_enabled


def refuse_unrouted_move(
    request: Any, members: Iterable[Any], new_config: Mapping[str, Any] | None
) -> None:
    """Refuse filing unrouted sessions under a project that enforces a connection.

    An unrouted session would keep its own credentials in an enforcing project.

    :param request: The request, for the server's ``project_connections`` flag.
    :param members: The sessions being moved (a session's family).
    :param new_config: The target project's ``config``.
    :raises ProjectConnectionError: When a member is unrouted and the project enforces.
    """
    if not connections_enabled(request):
        return
    for member in members:
        refuse_move_into_enforcing_project(
            routing_label_value=member.labels.get(PROJECT_CONNECTION_LABEL_KEY),
            new_config=new_config,
        )


class SessionMove:
    """One session's move between projects; remembers the project it left."""

    def __init__(self, session_id: str, previous_project_id: str | None, enabled: bool) -> None:
        self._session_id = session_id
        self._previous_project_id = previous_project_id
        self._enabled = enabled

    @classmethod
    async def begin(cls, request: Any, conversation_store: Any, session_id: str) -> SessionMove:
        """Read the session's project before the move is written.

        :param request: The request, for the server's ``project_connections`` flag.
        :param conversation_store: The conversation store.
        :param session_id: The session being moved.
        """
        if not connections_enabled(request):
            return cls(session_id, None, False)
        before = await asyncio.to_thread(conversation_store.get_conversation, session_id)
        return cls(session_id, before.project_id if before else None, True)

    async def rebind(
        self,
        conversation_store: Any,
        project_store: Any,
        *,
        user_id: str | None,
        new_project_id: str | None,
    ) -> None:
        """Apply the written move to the session's connection.

        :param conversation_store: The conversation store.
        :param project_store: The project store.
        :param user_id: The person moving the session.
        :param new_project_id: The project the session now belongs to, or ``None``.
        """
        if not self._enabled:
            return
        await asyncio.to_thread(
            rebind_session_project,
            conversation_store,
            project_store,
            session_id=self._session_id,
            user_id=user_id,
            previous_project_id=self._previous_project_id,
            new_project_id=new_project_id,
        )
