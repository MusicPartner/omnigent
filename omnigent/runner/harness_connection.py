"""Deliver a project's managed connection to an SDK harness (fork feature).

A Copilot SDK, Copilot CLI, Claude SDK or Codex SDK session whose project binds a
managed connection carries the routing labels the server sets at create
(``omnigent.project_connection`` and ``omnigent.managed_connection``). At session
init the connection's route source (:func:`prepare_route`) fetches the connection's key
from the credential broker (as the native Claude and Codex launches do); the runtime keeps
the route with the session. Every harness spawn for the session, including a respawn after
a model change, then adds the handoff to the harness environment: the route itself for
Copilot (``omnigent.inner.copilot_provider``), the connection's Claude or Codex environment
for the SDK harnesses (``omnigent.inner.sdk_connection_handoff``).

Upstream's provider variables cannot carry the Claude and Codex handoff: they turn a
literal key into a shell command on the CLI's arguments, and hold neither the reporting
headers nor "keep the person's own login".

When the key cannot be fetched the session refuses to start instead of running
on the user's own login.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, replace

from omnigent.gateway_models import models_for_family
from omnigent.harness_plugins import model_env_keys
from omnigent.inner.copilot_provider import copilot_route, provider_handoff_env
from omnigent.inner.sdk_connection_handoff import handoff_env
from omnigent.model_routes import PreparedRoute, RouteRequest, sign_in_adapter
from omnigent.project_connections import (
    MANAGED_CONNECTION_LABEL_KEY,
    PROJECT_CONNECTION_LABEL_KEY,
    ProjectConnectionError,
    split_routing_label,
)
from omnigent.runner.managed_connection_delivery import (
    NETWORK_REDIRECT_ENV,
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
    host_network_env,
)
from omnigent.runtime.launch_contributions import LaunchContribution, LaunchRequest

_logger = logging.getLogger(__name__)

SOURCE_ID = "managed-connection"
# Canonical harness names that run each family: Copilot is the SDK and ACP for
# ``acp:copilot-cli``. The labels are also set for the native harnesses, which fetch
# their own key at launch, so the harness decides.
_FAMILY_HARNESSES: dict[str, frozenset[str]] = {
    "copilot": frozenset({"copilot", "acp"}),
    "claude": frozenset({"claude-sdk"}),
    "codex": frozenset({"codex"}),
}
_NOT_FETCHED = "The project's managed connection was not fetched for this session; start it again."


@dataclass(frozen=True)
class _Managed:
    """What the route source keeps of one session's connection."""

    connection_id: str
    delivered: DeliveredConnection | None


def _routing(labels: Mapping[str, str] | None) -> tuple[str, str] | None:
    """The ``(family, connection id)`` the session's labels route through, or ``None``."""
    labels = labels or {}
    family, _ = split_routing_label(labels.get(PROJECT_CONNECTION_LABEL_KEY))
    connection_id = labels.get(MANAGED_CONNECTION_LABEL_KEY)
    if family not in _FAMILY_HARNESSES or not connection_id:
        return None
    return family, connection_id


def _runs_family(family: str, harness: str | None, *, unknown: bool = False) -> bool:
    """Whether *harness* runs *family*; *unknown* answers for no harness."""
    if harness is None:
        return unknown
    from omnigent.harness_aliases import canonicalize_harness

    return (canonicalize_harness(harness) or harness) in _FAMILY_HARNESSES[family]


def connection_route(
    family: str,
    connection_id: str,
    delivered: DeliveredConnection | None,
    refusal: str | None = None,
) -> PreparedRoute:
    """The session's route over a fetched connection, or its refusal.

    Copilot on a passthrough key has no provider here: its key is the person's GitHub
    token, which is read at each spawn and never kept with the session.

    :param delivered: The fetched connection; ``None`` when it could not be fetched.
    :param refusal: Why it could not be fetched.
    """
    managed = _Managed(connection_id, delivered)
    if delivered is None or delivered.subscription or family != "copilot":
        own_login = delivered is not None and delivered.subscription
        return PreparedRoute(
            SOURCE_ID, family, refusal=refusal, own_login=own_login, detail=managed
        )
    route = copilot_route(
        delivered.base_url,
        delivered.api_key,
        models_for_family(delivered.models, family),
        delivered.headers,
    )
    return replace(route, detail=managed)


async def prepare_route(
    request: RouteRequest,
    *,
    fetch: Callable[..., Awaitable[DeliveredConnection]] = fetch_managed_connection,
) -> PreparedRoute | None:
    """Fetch the key of a routed session's connection; never raises.

    A failure is kept as the route's refusal and raised by :func:`spawn_contribution`
    when the harness spawns. A native harness fetches its own key, so nothing here.

    :param request: The session's init labels and harness.
    :param fetch: The broker fetch (tests inject a fake).
    """
    routed = _routing(request.labels)
    if routed is None or not _runs_family(routed[0], request.harness, unknown=True):
        return None
    family, connection_id = routed
    delivered, refusal = None, None
    try:
        if not request.server_url:
            raise ProjectConnectionError(
                "The project's managed connection cannot be used: the runner has no server URL."
            )
        delivered = await fetch(
            connection_id, session_id=request.session_id, server_url=request.server_url
        )
    except ProjectConnectionError as exc:
        refusal = exc.message
        _logger.warning(
            "managed connection for session %s unavailable: %s", request.session_id, exc
        )
    return connection_route(family, connection_id, delivered, refusal)


def _copilot_handoff(route: PreparedRoute, delivered: DeliveredConnection) -> dict[str, str]:
    """The Copilot handoff; a passthrough key's provider takes this host's GitHub sign-in."""
    if delivered.subscription:
        adapter = sign_in_adapter("copilot")
        token = adapter.token() if adapter is not None else None
        route = copilot_route(
            *copilot_passthrough_provider(delivered, token.token if token else None)
        )
    return provider_handoff_env(route)


def _sdk_handoff(
    family: str, delivered: DeliveredConnection, harness: str, spawn_env: Mapping[str, str] | None
) -> dict[str, str]:
    """The Claude SDK or Codex SDK handoff, with the model the connection serves."""
    model_env = model_env_keys()[harness]
    requested = (spawn_env or {}).get(model_env)
    if family == "claude":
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


def spawn_contribution(request: LaunchRequest) -> LaunchContribution | None:
    """The connection handoff for a routed session's harness spawn; ``None`` when unrouted.

    Only the host operator's proxy and CA settings may reach a managed session.

    :raises ProjectConnectionError: When the session is routed but has no key.
    """
    routed = _routing(request.labels)
    if routed is None or not _runs_family(routed[0], request.harness):
        return None
    family, connection_id = routed
    route = request.route
    managed = route.detail if route is not None else None
    if (
        route is None
        or not isinstance(managed, _Managed)
        or managed.connection_id != connection_id
    ):
        raise ProjectConnectionError(_NOT_FETCHED)
    if managed.delivered is None:
        raise ProjectConnectionError(route.refusal or _NOT_FETCHED)
    if family == "copilot":
        handoff = _copilot_handoff(route, managed.delivered)
    else:
        handoff = _sdk_handoff(family, managed.delivered, request.harness, request.env)
    return LaunchContribution(
        env={**{name: value for name, value in host_network_env().items() if value}, **handoff},
        env_unset=frozenset((*NETWORK_REDIRECT_ENV, *handoff)),
    )
