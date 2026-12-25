"""The managed connection of a native Copilot launch.

The route is prepared at each launch, with a fresh key. A session without one runs on the
host's own login, so its project is checked at the launch too: enforcing can be switched on,
a session moved or its agent's harness changed after the session was created.
"""

from __future__ import annotations

import urllib.parse
from collections.abc import Mapping
from typing import Any

import httpx

from omnigent._fork.copilot_native_launch import HARNESS
from omnigent._fork.project_connection_runner import server_may_have_connections
from omnigent.model_routes import PreparedRoute
from omnigent.project_connections import (
    MANAGED_CONNECTION_LABEL_KEY,
    PROJECT_CONNECTION_LABEL_KEY,
    ProjectConnectionError,
    connections_from_config,
    split_routing_label,
)
from omnigent.runner.harness_connection import delivered_connection, prepare_connection
from omnigent.runner.managed_connection_delivery import fetch_managed_connection
from omnigent.runtime.launch_contributions import route_request
from omnigent.util.http_retry import wait_out_rate_limits

_FAMILY = "copilot"
_READ_TIMEOUT_S = 10.0
_ENFORCED = (
    "The project enforces its copilot connection, and this session was not set up to use it, so "
    "it would run on the host's own login. Start a new session in the project instead. The "
    "session was not started."
)
_UNKNOWN = (
    "Omnigent could not read whether this session's project enforces a copilot connection, so "
    "the session was not started on the host's own login. Check this host's connection to the "
    "server, then start the session again."
)


async def native_copilot_route(
    session_id: str, server_client: httpx.AsyncClient, session: Mapping[str, Any]
) -> PreparedRoute | None:
    """The route of the session's Copilot connection, or ``None`` for the host's own login.

    :param session: The session as the server has it now.
    :raises ProjectConnectionError: When the connection cannot be fetched, or a session without
        one belongs to a project that enforces it or cannot be read.
    """
    labels = session.get("labels") or {}
    family, _ = split_routing_label(labels.get(PROJECT_CONNECTION_LABEL_KEY))
    connection_id = labels.get(MANAGED_CONNECTION_LABEL_KEY)
    if family == _FAMILY and connection_id:
        route = await prepare_connection(
            route_request(session_id, HARNESS, labels),
            _FAMILY,
            connection_id,
            fetch=fetch_managed_connection,
        )
        delivered_connection(route, _FAMILY, connection_id)
        return route
    filed = session.get("project_id") or session.get("parent_session_id")
    if filed and await server_may_have_connections(server_client):
        try:
            config = await _project_config(server_client, session)
            binding = connections_from_config(config).get(_FAMILY)
        except (httpx.HTTPError, ValueError, ProjectConnectionError) as exc:
            raise ProjectConnectionError(_UNKNOWN) from exc
        if binding is not None and binding.enforce:
            raise ProjectConnectionError(_ENFORCED)
    return None


async def _project_config(
    server_client: httpx.AsyncClient, session: Mapping[str, Any]
) -> dict[str, Any]:
    """The config of the session's project; a sub-agent is filed in none and uses its parent's."""

    async def read(path: str) -> dict[str, Any]:
        response = await wait_out_rate_limits(
            lambda: server_client.get(path, timeout=_READ_TIMEOUT_S), budget_s=_READ_TIMEOUT_S
        )
        found = response.raise_for_status().json()
        if not isinstance(found, dict):
            raise ValueError(f"{path} did not answer with an object")
        return found

    while not session.get("project_id") and session.get("parent_session_id"):
        parent = urllib.parse.quote(session["parent_session_id"], safe="")
        session = await read(f"/v1/sessions/{parent}?include_items=false")
    if not session.get("project_id"):
        return {}
    project = await read(f"/v1/projects/{urllib.parse.quote(session['project_id'], safe='')}")
    config = project.get("config")
    # A project shared with the caller comes with an empty config, whatever it enforces.
    if project.get("shared") or not isinstance(config, dict):
        raise ValueError("the project's config cannot be read")
    return config
