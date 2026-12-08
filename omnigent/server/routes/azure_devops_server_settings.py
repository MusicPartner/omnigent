"""Read-only view of the server's Azure DevOps Server host configuration (admin).

``GET /v1/azure-devops-server`` lists the configured hosts (authority, prefix and api-version
only, never credentials), the ``azure_devops_server`` feature state, and for each connected
host whether it applies the list to its runners. While the feature is off it reports no
hosts and no connected hosts.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request

from omnigent.git_providers.azure_devops_server import parse_server_entry
from omnigent.git_providers.azure_devops_server_config import server_stamp
from omnigent.host.frames import CAP_AZURE_DEVOPS_SERVER_CONFIG
from omnigent.server.auth import AuthProvider
from omnigent.server.feature_flags import Feature
from omnigent.server.routes.sharing import _require_admin
from omnigent.stores.permission_store import PermissionStore


def settings_payload(request: Request) -> dict[str, Any]:
    """The configured hosts, the feature state and each connected host's recognition."""
    enabled = request.app.state.feature_flags.enabled(Feature.AZURE_DEVOPS_SERVER)
    stamp = server_stamp()
    if not enabled or stamp is None:
        return {"enabled": enabled, "hosts": [], "connected_hosts": []}
    parsed = (parse_server_entry(entry) for entry in stamp.entries)
    hosts = [
        {"authority": host.authority, "prefix": host.prefix, "api_version": host.api_version}
        for host in sorted((h for h in parsed if h is not None), key=lambda h: h.authority)
    ]
    registry = request.app.state.host_registry
    connected: list[dict[str, Any]] = []
    for host_id in registry.online_host_ids():
        conn = registry.get(host_id)
        if conn is None:
            continue
        connected.append(
            {
                "host_id": host_id,
                "name": conn.hello.name,
                "recognizes": CAP_AZURE_DEVOPS_SERVER_CONFIG in conn.hello.capabilities,
            }
        )
    return {"enabled": True, "hosts": hosts, "connected_hosts": connected}


def create_azure_devops_server_settings_router(
    auth_provider: AuthProvider | None = None,
    permission_store: PermissionStore | None = None,
) -> APIRouter:
    """Build the admin Azure DevOps Server settings router (mounted under ``/v1``)."""
    router = APIRouter()

    @router.get("/azure-devops-server")
    async def get_azure_devops_server(request: Request) -> dict[str, Any]:
        """Report the effective Server host list and which connected hosts apply it."""
        await _require_admin(request, auth_provider, permission_store)
        return settings_payload(request)

    return router
