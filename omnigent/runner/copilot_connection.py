"""Deliver a project's managed connection to a Copilot harness (fork feature).

A Copilot SDK or Copilot CLI session whose project binds a managed ``copilot``
connection carries the routing labels the server sets at create
(``omnigent.project_connection`` and ``omnigent.managed_connection``). At session
init the runner reads them from the init envelope, fetches the connection's key
from the credential broker (as the native Claude and Codex launches do), and
remembers it for the session. Every harness spawn for the session, including a
respawn after a model change, then adds the provider handoff
(``omnigent.inner.copilot_provider``) to the harness environment.

When the key cannot be fetched the session refuses to start instead of running
on the user's GitHub Copilot sign-in.
"""

from __future__ import annotations

import functools
import logging
import os
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

from omnigent.gateway_models import models_for_family
from omnigent.inner.copilot_provider import provider_handoff_env
from omnigent.inner.secret_env import set_env_values
from omnigent.project_connections import (
    MANAGED_CONNECTION_LABEL_KEY,
    PROJECT_CONNECTION_LABEL_KEY,
    ProjectConnectionError,
    split_routing_label,
)
from omnigent.runner.managed_connection_delivery import (
    DeliveredConnection,
    fetch_managed_connection,
)

_logger = logging.getLogger(__name__)

_FAMILY = "copilot"
# Canonical harness names that run Copilot: the SDK, and ACP for ``acp:copilot-cli``.
# The server sets the routing labels only for those, so the label decides.
_COPILOT_HARNESSES = frozenset({"copilot", "acp"})
_SERVER_URL_ENV = "RUNNER_SERVER_URL"


@dataclass
class _Route:
    connection_id: str
    delivered: DeliveredConnection | None = None
    error: str | None = None


_routes: dict[str, _Route] = {}


def note_session_labels(session_id: str, labels: Mapping[str, str] | None) -> None:
    """Record whether a session is routed through a managed Copilot connection.

    :param session_id: The session being initialized.
    :param labels: The session's labels from the init envelope.
    """
    labels = labels or {}
    family, _ = split_routing_label(labels.get(PROJECT_CONNECTION_LABEL_KEY))
    connection_id = labels.get(MANAGED_CONNECTION_LABEL_KEY)
    if family != _FAMILY or not connection_id:
        _routes.pop(session_id, None)
        return
    current = _routes.get(session_id)
    if current is None or current.connection_id != connection_id:
        _routes[session_id] = _Route(connection_id)


async def prepare_session(
    session_id: str,
    *,
    fetch: Callable[..., Awaitable[DeliveredConnection]] = fetch_managed_connection,
    environ: Mapping[str, str] | None = None,
) -> None:
    """Fetch the key of a routed session's connection; never raises.

    A failure is kept and raised by :func:`harness_env` when the harness spawns.

    :param session_id: The session being initialized.
    :param fetch: The broker fetch (tests inject a fake).
    :param environ: The runner environment holding the server URL.
    """
    route = _routes.get(session_id)
    if route is None:
        return
    server_url = (environ if environ is not None else os.environ).get(_SERVER_URL_ENV, "")
    try:
        if not server_url:
            raise ProjectConnectionError(
                "The project's managed connection cannot be used: the runner has no server URL."
            )
        route.delivered = await fetch(
            route.connection_id, session_id=session_id, server_url=server_url
        )
        route.error = None
    except ProjectConnectionError as exc:
        route.delivered, route.error = None, exc.message
        _logger.warning("copilot connection for session %s unavailable: %s", session_id, exc)


def harness_env(session_id: str, harness: str) -> dict[str, str]:
    """The provider handoff for a routed Copilot session's harness; empty otherwise.

    :param session_id: The session whose harness spawns.
    :param harness: The canonical harness, e.g. ``"copilot"``.
    :raises ProjectConnectionError: When the session is routed but has no key.
    """
    route = _routes.get(session_id)
    if route is None or harness not in _COPILOT_HARNESSES:
        return {}
    if route.delivered is None:
        raise ProjectConnectionError(
            route.error
            or "The project's managed connection was not fetched for this session; start it again."
        )
    delivered = route.delivered
    return provider_handoff_env(
        delivered.base_url,
        delivered.api_key,
        models_for_family(delivered.models, _FAMILY),
        delivered.headers,
    )


def forget_session(session_id: str) -> None:
    """Drop a closed session's connection."""
    _routes.pop(session_id, None)


# -- wrappers registered in omnigent._fork.copilot_connections ---------------


def wrap_parse_envelope(original: Callable[..., Any]) -> Callable[..., Any]:
    """Record the routing labels of every parsed session init envelope."""

    @functools.wraps(original)
    def parse(body: Any) -> Any:
        envelope = original(body)
        if envelope is not None:
            note_session_labels(envelope.session_id, envelope.snapshot.labels)
        return envelope

    return parse


def wrap_ensure_router(original: Callable[..., Awaitable[None]]) -> Callable[..., Awaitable[None]]:
    """Fetch the connection at session init, next to the routing endpoint start."""

    @functools.wraps(original)
    async def ensure(session_id: str, *args: Any, **kwargs: Any) -> None:
        await original(session_id, *args, **kwargs)
        await prepare_session(session_id)

    return ensure


def wrap_build_spawn_env(original: Callable[..., Any]) -> Callable[..., Any]:
    """Add the provider handoff to a routed Copilot session's harness environment."""
    from omnigent.harness_aliases import canonicalize_harness

    @functools.wraps(original)
    def build(spec: Any, harness: str, *args: Any, **kwargs: Any) -> Any:
        env = original(spec, harness, *args, **kwargs)
        session_id = kwargs.get("session_id")
        if env is not None and session_id:
            set_env_values(env, harness_env(session_id, canonicalize_harness(harness) or harness))
        return env

    return build


def wrap_forget(original: Callable[[str], None]) -> Callable[[str], None]:
    """Drop the connection when the runner forgets the session."""

    @functools.wraps(original)
    def forget(session_id: str) -> None:
        original(session_id)
        forget_session(session_id)

    return forget
