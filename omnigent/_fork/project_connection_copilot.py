"""The managed connection of a native Copilot launch.

The route is prepared at each launch, with a fresh key. A session without one runs on the
host's own login, so its project is checked at the launch too: enforcing can be switched on,
a session moved or its agent's harness changed after the session was created. So are launch
arguments that leave the connection: a session's arguments can be replaced at any time.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import httpx

from omnigent._fork.copilot_native_launch import HARNESS
from omnigent._fork.project_connection_enforce import (
    is_routed_for,
    project_enforces,
    refuse_enforced_start,
    unread_project,
)
from omnigent.model_routes import PreparedRoute
from omnigent.project_connections import (
    MANAGED_CONNECTION_LABEL_KEY,
    refused_launch_argument,
)
from omnigent.runner.harness_connection import delivered_connection, prepare_connection
from omnigent.runner.managed_connection_delivery import fetch_managed_connection
from omnigent.runtime.launch_contributions import route_request

_FAMILY = "copilot"


async def native_copilot_route(
    session_id: str, server_client: httpx.AsyncClient, session: Mapping[str, Any]
) -> PreparedRoute | None:
    """The route of the session's Copilot connection, or ``None`` for the host's own login.

    :param session: The session as the server has it now.
    :raises ProjectConnectionError: When the connection cannot be fetched, or a session without
        one, or with launch arguments that leave it, belongs to a project that enforces it or
        cannot be read.
    """
    labels = session.get("labels") or {}
    routed = is_routed_for(_FAMILY, labels)
    # Only what the person or a client stored: Omnigent adds its own --resume at the launch.
    launch_args = session.get("terminal_launch_args") or []
    filed = session.get("project_id") or session.get("parent_session_id")
    if filed and (not routed or refused_launch_argument(_FAMILY, launch_args)):
        enforced = await project_enforces(_FAMILY, session, server_client)
        if enforced is None:
            raise unread_project(_FAMILY)
        if enforced:
            refuse_enforced_start(_FAMILY, launch_args, routed=routed)
    if not routed:
        return None
    connection_id = labels[MANAGED_CONNECTION_LABEL_KEY]
    route = await prepare_connection(
        route_request(session_id, HARNESS, labels),
        _FAMILY,
        connection_id,
        fetch=fetch_managed_connection,
    )
    delivered_connection(route, _FAMILY, connection_id)
    return route
