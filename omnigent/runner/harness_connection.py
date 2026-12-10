"""Deliver a project's managed connection to an SDK harness (fork feature).

A Copilot SDK, Copilot CLI, Claude SDK or Codex SDK session whose project binds a
managed connection carries the routing labels the server sets at create
(``omnigent.project_connection`` and ``omnigent.managed_connection``). At session
init the runner reads them from the init envelope, fetches the connection's key
from the credential broker (as the native Claude and Codex launches do), and
remembers it for the session. Every harness spawn for the session, including a
respawn after a model change, then adds the handoff to the harness environment:
the provider handoff for Copilot (``omnigent.inner.copilot_provider``), the
connection's Claude or Codex environment for the SDK harnesses
(``omnigent.inner.sdk_connection_handoff``).

When the key cannot be fetched the session refuses to start instead of running
on the user's own login.
"""

from __future__ import annotations

import functools
import logging
import os
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

from omnigent.gateway_models import models_for_family
from omnigent.harness_plugins import model_env_keys
from omnigent.inner.copilot_provider import provider_handoff_env
from omnigent.inner.sdk_connection_handoff import handoff_env
from omnigent.inner.secret_env import set_env_values
from omnigent.project_connections import (
    MANAGED_CONNECTION_LABEL_KEY,
    PROJECT_CONNECTION_LABEL_KEY,
    ProjectConnectionError,
    split_routing_label,
)
from omnigent.runner.copilot_github_token import read_copilot_github_token
from omnigent.runner.managed_connection_delivery import (
    DeliveredConnection,
    claude_env,
    claude_model_for,
    claude_settings_env,
    codex_config_overrides,
    codex_env,
    codex_model_entry,
    codex_model_name,
    copilot_passthrough_provider,
    fetch_managed_connection,
    pin_host_network_env,
)

_logger = logging.getLogger(__name__)

# Canonical harness names that run each family: Copilot is the SDK and ACP for
# ``acp:copilot-cli``. The labels are also set for the native harnesses, which fetch
# their own key at launch, so the harness decides.
_FAMILY_HARNESSES: dict[str, frozenset[str]] = {
    "copilot": frozenset({"copilot", "acp"}),
    "claude": frozenset({"claude-sdk"}),
    "codex": frozenset({"codex"}),
}
_SERVER_URL_ENV = "RUNNER_SERVER_URL"


@dataclass
class _Route:
    family: str
    connection_id: str
    delivered: DeliveredConnection | None = None
    error: str | None = None


_routes: dict[str, _Route] = {}


def note_session_labels(session_id: str, labels: Mapping[str, str] | None) -> None:
    """Record whether a session is routed through a managed connection.

    :param session_id: The session being initialized.
    :param labels: The session's labels from the init envelope.
    """
    labels = labels or {}
    family, _ = split_routing_label(labels.get(PROJECT_CONNECTION_LABEL_KEY))
    connection_id = labels.get(MANAGED_CONNECTION_LABEL_KEY)
    if family not in _FAMILY_HARNESSES or not connection_id:
        _routes.pop(session_id, None)
        return
    current = _routes.get(session_id)
    if current is None or current.connection_id != connection_id:
        _routes[session_id] = _Route(family, connection_id)


async def prepare_session(
    session_id: str,
    harness: str | None = None,
    *,
    fetch: Callable[..., Awaitable[DeliveredConnection]] = fetch_managed_connection,
    environ: Mapping[str, str] | None = None,
) -> None:
    """Fetch the key of a routed session's connection; never raises.

    A failure is kept and raised by :func:`harness_env` when the harness spawns.

    :param session_id: The session being initialized.
    :param harness: The session's harness; a native one fetches its own key, so nothing here.
    :param fetch: The broker fetch (tests inject a fake).
    :param environ: The runner environment holding the server URL.
    """
    route = _routes.get(session_id)
    if route is None or not _runs_family(route, harness, unknown=True):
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
        _logger.warning("managed connection for session %s unavailable: %s", session_id, exc)


def _runs_family(route: _Route, harness: str | None, *, unknown: bool = False) -> bool:
    """Whether *harness* runs the route's family; *unknown* answers for no harness."""
    if harness is None:
        return unknown
    from omnigent.harness_aliases import canonicalize_harness

    return (canonicalize_harness(harness) or harness) in _FAMILY_HARNESSES[route.family]


def harness_env(
    session_id: str, harness: str, spawn_env: Mapping[str, str] | None = None
) -> dict[str, str]:
    """The connection handoff for a routed session's harness; empty otherwise.

    :param session_id: The session whose harness spawns.
    :param harness: The canonical harness, e.g. ``"copilot"`` or ``"claude-sdk"``.
    :param spawn_env: The harness's spawn environment so far, which names the model.
    :raises ProjectConnectionError: When the session is routed but has no key.
    """
    route = _routes.get(session_id)
    if route is None or not _runs_family(route, harness):
        return {}
    if route.delivered is None:
        raise ProjectConnectionError(
            route.error
            or "The project's managed connection was not fetched for this session; start it again."
        )
    delivered = route.delivered
    if route.family == "copilot":
        if delivered.subscription:
            # Read at each spawn and kept only in the harness environment.
            return provider_handoff_env(
                *copilot_passthrough_provider(delivered, read_copilot_github_token())
            )
        return provider_handoff_env(
            delivered.base_url,
            delivered.api_key,
            models_for_family(delivered.models, route.family),
            delivered.headers,
        )
    model_env = model_env_keys()[harness]
    requested = (spawn_env or {}).get(model_env)
    if route.family == "claude":
        # The model the connection serves; the session's own is kept when it offers it.
        model = claude_model_for(delivered, requested)
        # The key stays out of the argv-visible settings. A virtual-key connection pins its
        # attribution headers there; a subscription's passthrough key travels in the environment.
        pinned = claude_settings_env(delivered)
        if delivered.subscription:
            pinned.pop("ANTHROPIC_CUSTOM_HEADERS", None)
        handoff = handoff_env("claude", claude_env(delivered), settings_env=pinned)
    else:
        entry = codex_model_entry(delivered, requested)
        model = codex_model_name(delivered, entry) if entry else None
        handoff = handoff_env(
            "codex",
            codex_env(delivered),
            config_overrides=tuple(codex_config_overrides(delivered, model_pick=requested)),
        )
    return {**handoff, **({model_env: model} if model else {})}


def forget_session(session_id: str) -> None:
    """Drop a closed session's connection."""
    _routes.pop(session_id, None)


# -- wrappers registered in omnigent._fork.harness_connections ---------------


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
    async def ensure(session_id: str, harness: str | None, *args: Any, **kwargs: Any) -> None:
        await original(session_id, harness, *args, **kwargs)
        await prepare_session(session_id, harness)

    return ensure


def wrap_build_spawn_env(original: Callable[..., Any]) -> Callable[..., Any]:
    """Add the connection handoff to a routed session's harness environment."""
    from omnigent.harness_aliases import canonicalize_harness

    @functools.wraps(original)
    def build(spec: Any, harness: str, *args: Any, **kwargs: Any) -> Any:
        env = original(spec, harness, *args, **kwargs)
        session_id = kwargs.get("session_id")
        if env is not None and session_id:
            handoff = harness_env(session_id, canonicalize_harness(harness) or harness, env)
            if handoff:
                # Only the host operator's proxy and CA settings may reach a managed session.
                pin_host_network_env(env)
            set_env_values(env, handoff)
        return env

    return build


def wrap_forget(original: Callable[[str], None]) -> Callable[[str], None]:
    """Drop the connection when the runner forgets the session."""

    @functools.wraps(original)
    def forget(session_id: str) -> None:
        original(session_id)
        forget_session(session_id)

    return forget
