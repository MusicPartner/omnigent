"""The fork's additions to the server app: state, routes and host events.

``omnigent.server.app.create_app`` calls :func:`prepare` once its config and feature
flags are resolved, :meth:`ForkServer.install` once the app exists, and one method at
each later point of use. Everything else the fork adds to the app lives here, so an
upstream change to ``create_app`` or to a router factory meets only those calls.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from omnigent._fork import project_connection_launch
from omnigent._fork.central_settings.host import push_to_host
from omnigent._fork.central_settings.state import CentralSettings, build_central_settings
from omnigent.server.feature_flags import Feature, FeatureFlags

if TYPE_CHECKING:
    from fastapi import FastAPI

    from omnigent.db.utils import SchemaOptions
    from omnigent.managed_connections import ManagedConnections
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
    central_settings: CentralSettings

    def install(
        self,
        app: FastAPI,
        *,
        project_store: ProjectStore | None,
        conversation_store: ConversationStore,
        auth_provider: AuthProvider | None,
        host_registry: HostRegistry,
        host_store: HostStore | None,
        managed_connections: ManagedConnections | None,
        runner_router: RunnerRouter,
    ) -> None:
        """Set the fork's app state and mount its routes, ahead of upstream's routers.

        Each router is mounted under the condition its upstream counterpart uses: the
        connection routes need a project store and the ACP model-options route a host store.
        The runner router gets the local runner transport the environment configures.
        """
        from omnigent._fork.central_settings.routes import create_central_settings_router
        from omnigent.gateway_discovery import gateway_policy_from_config
        from omnigent.project_connections import project_required_from_config
        from omnigent.server import windows_runner_transport

        windows_runner_transport.select_local_runner_transport(runner_router)
        app.state.project_store = project_store
        app.state.project_required = project_required_from_config(self.config)
        # The host credential broker looks stores up as ``<provider>_store``.
        app.state.managed_connections_store = managed_connections
        app.state.managed_connections_client = None
        if managed_connections is not None:
            managed_connections.project_store = project_store
            managed_connections.session_store = conversation_store
            managed_connections.gateway_policy = gateway_policy_from_config(self.config)
            # Gateway reporting headers follow their release flag.
            managed_connections.attribution_headers_enabled = self.feature_flags.enabled(
                Feature.CONNECTION_ATTRIBUTION_HEADERS
            )
        project_connection_launch.configure_server(
            self.feature_flags.enabled(Feature.PROJECT_CONNECTIONS)
        )

        app.include_router(
            create_central_settings_router(
                self.central_settings,
                auth_provider=auth_provider,
                permission_store=self.permission_store,
            ),
            prefix="/v1",
            tags=["central settings"],
        )
        if project_store is not None:
            from omnigent._fork.project_connection_routes import build_connections_router
            from omnigent.server.routes import projects

            app.include_router(
                build_connections_router(
                    projects,
                    project_store,
                    auth_provider,
                    conversation_store,
                    self.permission_store,
                ),
                prefix="/v1",
                tags=["projects"],
            )
        if host_store is not None:
            from omnigent.server import fork_acp_model_options
            from omnigent.server.routes import hosts

            app.include_router(
                fork_acp_model_options.build_router(
                    hosts,
                    host_registry=host_registry,
                    host_store=host_store,
                    auth_provider=auth_provider,
                ),
                prefix="/v1",
                tags=["hosts"],
            )
        if managed_connections is not None:
            from omnigent.server.routes.managed_connections import (
                create_managed_connections_router,
            )

            app.include_router(
                create_managed_connections_router(
                    managed_connections, auth_provider, self.permission_store
                ),
                prefix="/v1",
                tags=["managed_connections"],
            )

    def add_frontend_features(self, features: dict[str, bool], flags: FeatureFlags) -> None:
        """Add what the web reads about the fork's features to *features*.

        :param features: The response's feature map, e.g. ``{"spaces": False}``; changed in place.
        :param flags: The app's flags at the time of the request.
        """
        for feature in _WEB_FEATURES:
            features[feature.value] = flags.enabled(feature)
        # The web shows the Central settings section while any of its settings is on.
        features["central_settings"] = self.central_settings.any_enabled()

    async def seed_host_agents(self, connection: Any | None) -> None:
        """Seed picker agents for the ACP agents a host advertises, before clients refetch.

        :param connection: The host's registry connection, or ``None`` once it is gone.
        """
        from omnigent.server import fork_picker_agents

        await fork_picker_agents.seed_for_connection(connection)

    def override_runner_ws_factory(self, runner_router: RunnerRouter) -> None:
        """Keep the local runner transport's terminal socket once startup set the tunnel's."""
        from omnigent.server import windows_runner_transport

        windows_runner_transport.override_runner_ws_factory(runner_router)

    def host_connected(self, connection: Any | None) -> None:
        """Send a newly connected host this server's central settings.

        :param connection: The host's registry connection, or ``None`` when it already left.
        """
        if connection is not None:
            push_to_host(self.central_settings, connection)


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
    from omnigent.stores.central_settings_store import CentralSettingsStore

    store = (
        CentralSettingsStore(permission_store.storage_location, **schema_kwargs)
        if permission_store is not None
        else None
    )
    central_settings = build_central_settings(
        config=config, environ=os.environ, store=store, feature_enabled=feature_flags.enabled
    )
    if store is not None:
        store.read_all()  # not even the first launch queries when nothing is enforced
    return ForkServer(config, feature_flags, permission_store, central_settings)
