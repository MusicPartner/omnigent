"""Read-only view of the server's choice on sending every Copilot CLI tool call to policies.

``GET /v1/acp-policy`` (admin) reports whether the ``acp_policy_all_tools`` release feature
is on and the effective value (feature on AND ``acp_policy.all_tools`` true in the server
config). The web UI shows it only while the feature is on.
"""

from __future__ import annotations

from fastapi import APIRouter, Request

from omnigent.inner.acp_policy_server_setting import server_value
from omnigent.server.auth import AuthProvider
from omnigent.server.feature_flags import Feature
from omnigent.server.routes.sharing import _require_admin
from omnigent.stores.permission_store import PermissionStore


def settings_payload(request: Request) -> dict[str, bool | str]:
    """The feature state, the value the server sends to runners, and who decides."""
    enabled = request.app.state.feature_flags.enabled(Feature.ACP_POLICY_ALL_TOOLS)
    value = server_value()
    return {
        "enabled": enabled,
        "effective": enabled and value is True,
        "source": "hosts" if value is None else "server",
    }


def create_acp_policy_settings_router(
    auth_provider: AuthProvider | None = None,
    permission_store: PermissionStore | None = None,
) -> APIRouter:
    """Build the admin Copilot policy settings router (mounted under ``/v1``)."""
    router = APIRouter()

    @router.get("/acp-policy")
    async def get_acp_policy(request: Request) -> dict[str, bool | str]:
        """Report whether every Copilot CLI tool call goes to policies."""
        await _require_admin(request, auth_provider, permission_store)
        return settings_payload(request)

    return router
