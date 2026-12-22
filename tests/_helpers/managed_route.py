"""A session routed through a managed connection, without a running runner."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from omnigent.harness_plugins import model_env_keys
from omnigent.model_routes import RouteRequest, sign_in_adapter
from omnigent.project_connections import (
    MANAGED_CONNECTION_LABEL_KEY,
    PROJECT_CONNECTION_LABEL_KEY,
)
from omnigent.runner import harness_connection
from omnigent.runner.managed_connection_delivery import NETWORK_REDIRECT_ENV, DeliveredConnection
from omnigent.runtime import launch_contributions
from omnigent.runtime.launch_contributions import LaunchRequest, LaunchStage

SERVER_URL = "http://server.example.com"


def routed_labels(family: str, connection_id: str) -> dict[str, str]:
    return {PROJECT_CONNECTION_LABEL_KEY: family, MANAGED_CONNECTION_LABEL_KEY: connection_id}


def route_session(
    session_id: str,
    family: str,
    connection_id: str,
    delivered: DeliveredConnection | None = None,
    *,
    refusal: str | None = None,
    enforced: bool = True,
) -> None:
    """Record the labels of a routed session and the route its init prepared.

    :param family: ``"copilot"``, ``"claude"`` or ``"codex"``.
    :param delivered: The fetched connection; ``None`` for a session whose key was refused.
    :param refusal: Why the key was refused.
    :param enforced: For a refused key, whether the project enforces the connection.
    """
    launch_contributions.note_session_labels(session_id, routed_labels(family, connection_id))
    launch_contributions._sessions[session_id].route = harness_connection.connection_route(
        family, connection_id, delivered, refusal, enforced=enforced
    )


async def prepare(
    session_id: str,
    harness: str | None = None,
    *,
    fetch: Callable[..., Awaitable[DeliveredConnection]],
    server_url: str = SERVER_URL,
) -> None:
    """Prepare a session's route with the managed connection source and *fetch*."""
    state = launch_contributions._sessions[session_id]
    request = RouteRequest(session_id, harness, state.labels, server_url, sign_in_adapter)
    state.route = await harness_connection.prepare_route(request, fetch=fetch)


def harness_env(
    session_id: str, harness: str, spawn_env: Mapping[str, str] | None = None
) -> dict[str, Any]:
    """The connection handoff a spawn of *harness* adds; empty when unrouted.

    A model in *spawn_env* is one the session or its agent chose.

    :raises ProjectConnectionError: When the session is routed but has no key.
    """
    state = launch_contributions._sessions.get(session_id)
    request = LaunchRequest(
        LaunchStage.WORKER_SPAWN,
        harness,
        harness,
        session_id,
        spawn_env,
        chosen_model=(spawn_env or {}).get(model_env_keys().get(harness, "")),
        labels=state.labels if state else None,
        route=state.route if state else None,
    )
    contribution = harness_connection.spawn_contribution(request)
    if contribution is None:
        return {}
    return {k: v for k, v in contribution.env.items() if k not in NETWORK_REDIRECT_ENV}


def forget_sessions() -> None:
    """Drop every session's launch state (test teardown)."""
    launch_contributions._sessions.clear()
