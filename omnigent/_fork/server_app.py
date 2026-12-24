"""The fork's additions to the server app: state, routes and host events.

``omnigent.server.app.create_app`` calls :func:`prepare` once its config and feature
flags are resolved, :meth:`ForkServer.install` once the app exists, and one method at
each later point of use, so an upstream change to ``create_app`` or to a router factory
meets only those calls. Each feature's topic registers a :class:`ServerPart` with what it
adds; this module imports no feature.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from omnigent.server.feature_flags import Feature, FeatureFlags

if TYPE_CHECKING:
    from fastapi import FastAPI

    from omnigent.db.utils import SchemaOptions
    from omnigent.runner.routing import RunnerRouter
    from omnigent.server.auth import AuthProvider
    from omnigent.server.host_registry import HostRegistry
    from omnigent.stores.conversation_store import ConversationStore
    from omnigent.stores.host_store import HostStore
    from omnigent.stores.permission_store import PermissionStore
    from omnigent.stores.project_store import ProjectStore

# Fork flags the web reads: admin sections (and their GET calls) mount only while on,
# and outbound privacy stops the web's GitHub image requests.
_WEB_FEATURES = (
    Feature.ACP_POLICY_ALL_TOOLS,
    Feature.AZURE_DEVOPS_SERVER,
    Feature.OUTBOUND_PRIVACY,
    Feature.UNATTENDED_SESSIONS,
)


@dataclass(frozen=True)
class AppStores:
    """The app's own stores and registries, for a part's state and routes.

    ``managed_connections`` is the connections feature's own store, opaque here.
    """

    project_store: ProjectStore | None
    conversation_store: ConversationStore
    auth_provider: AuthProvider | None
    host_registry: HostRegistry
    host_store: HostStore | None
    managed_connections: Any | None
    runner_router: RunnerRouter


@dataclass(frozen=True)
class ServerPart:
    """What one feature adds to the server app; a step it takes no part in stays ``None``.

    :ivar id: Unique name; registering it again replaces the part.
    :ivar order: Parts run in this order, whichever topic loads first; routes mount in it.
    :ivar build_settings: Builds :attr:`ForkServer.central_settings`, before the app exists.
    :ivar install: Sets app state and mounts routes, ahead of upstream's routers.
    :ivar add_frontend_features: Adds what the web reads to the ``/v1/info`` feature map.
    :ivar seed_host_agents: Runs when a host connects or changes, before clients refetch.
    :ivar host_connected: Runs with the host's registry connection once it is connected.
    :ivar override_runner_ws_factory: Runs once startup set the tunnel's terminal socket.
    """

    id: str
    order: int
    build_settings: (
        Callable[[Mapping[str, Any], FeatureFlags, PermissionStore | None, SchemaOptions], Any]
        | None
    ) = None
    install: Callable[[ForkServer, FastAPI, AppStores], None] | None = None
    add_frontend_features: Callable[[ForkServer, dict[str, bool]], None] | None = None
    seed_host_agents: Callable[[Any | None], Awaitable[None]] | None = None
    host_connected: Callable[[ForkServer, Any], None] | None = None
    override_runner_ws_factory: Callable[[RunnerRouter], None] | None = None


_parts: dict[str, ServerPart] = {}


def register_server_part(part: ServerPart) -> None:
    _parts[part.id] = part


def _ordered_parts() -> list[ServerPart]:
    return sorted(_parts.values(), key=lambda part: part.order)


@dataclass(frozen=True)
class ForkServer:
    """What the fork adds to one server app.

    :ivar config: The resolved server config, e.g. ``{"project_required": True}``.
    :ivar feature_flags: The flags the app was built with.
    :ivar permission_store: The account store, or ``None`` in single-user mode.
    :ivar central_settings: This server's enforced values, config pins and stored values.
    """

    config: Mapping[str, Any]
    feature_flags: FeatureFlags
    permission_store: PermissionStore | None
    central_settings: Any

    def install(
        self,
        app: FastAPI,
        project_store: ProjectStore | None,
        conversation_store: ConversationStore,
        managed_connections: Any | None,
    ) -> None:
        """Set each part's app state and mount its routes, ahead of upstream's routers.

        The parameters are what upstream keeps off ``app.state``; the rest is read from it.
        """
        stores = AppStores(
            project_store=project_store,
            conversation_store=conversation_store,
            auth_provider=app.state.mcp_registry_auth,
            host_registry=app.state.host_registry,
            host_store=app.state.host_store,
            managed_connections=managed_connections,
            runner_router=app.state.runner_router,
        )
        for part in _ordered_parts():
            if part.install is not None:
                part.install(self, app, stores)

    def add_frontend_features(self, features: dict[str, bool], flags: FeatureFlags) -> None:
        """Add what the web reads about the fork's features to *features*.

        :param features: The response's feature map, e.g. ``{"spaces": False}``; changed in place.
        :param flags: The app's flags at the time of the request.
        """
        for feature in _WEB_FEATURES:
            features[feature.value] = flags.enabled(feature)
        for part in _ordered_parts():
            if part.add_frontend_features is not None:
                part.add_frontend_features(self, features)

    async def seed_host_agents(self, connection: Any | None) -> None:
        """Seed picker agents for what a host advertises, before clients refetch.

        :param connection: The host's registry connection, or ``None`` once it is gone.
        """
        for part in _ordered_parts():
            if part.seed_host_agents is not None:
                await part.seed_host_agents(connection)

    def override_runner_ws_factory(self, runner_router: RunnerRouter) -> None:
        """Keep the local runner transport's terminal socket once startup set the tunnel's."""
        for part in _ordered_parts():
            if part.override_runner_ws_factory is not None:
                part.override_runner_ws_factory(runner_router)

    def host_connected(self, connection: Any | None) -> None:
        """Tell each part that a host connected.

        :param connection: The host's registry connection, or ``None`` when it already left.
        """
        if connection is None:
            return
        for part in _ordered_parts():
            if part.host_connected is not None:
                part.host_connected(self, connection)


def prepare(
    config: Mapping[str, Any],
    feature_flags: FeatureFlags,
    permission_store: PermissionStore | None,
    schema_kwargs: SchemaOptions,
) -> ForkServer:
    """Build the fork's server state and make its central settings current.

    :param config: The resolved server config.
    :param feature_flags: The flags the app is built with.
    :param permission_store: Its database also holds the stored central settings.
    :param schema_kwargs: Schema options of the app's own stores, e.g.
        ``{"schema_policy": "verify"}``.
    :raises ValueError: a central setting's config pin is invalid; the server does not start.
    """
    central_settings = None
    for part in _ordered_parts():
        if part.build_settings is not None:
            central_settings = part.build_settings(
                config, feature_flags, permission_store, schema_kwargs
            )
    return ForkServer(config, feature_flags, permission_store, central_settings)
