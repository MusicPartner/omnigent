"""Admin routes for central settings: ``GET /v1/central-settings`` and ``PUT .../{name}``.

Only settings whose release feature is on are listed or changeable. A change is pushed at
once to connected hosts that advertise the capability; runners pick it up at their next launch.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from omnigent._fork.central_settings import registry
from omnigent._fork.central_settings.host import push_to_online_hosts
from omnigent._fork.central_settings.registry import CentralSetting
from omnigent._fork.central_settings.state import (
    CentralSettings,
    InvalidSettingError,
    PinnedSettingError,
    StoreUnavailableError,
    UnknownSettingError,
)
from omnigent.server.auth import AuthProvider
from omnigent.server.routes._auth_helpers import get_user_id
from omnigent.server.routes.sharing import _require_admin
from omnigent.stores.permission_store import PermissionStore


class CentralSettingUpdate(BaseModel):
    """Body of ``PUT /v1/central-settings/{name}``; ``value`` is typed by the setting."""

    mode: str
    value: object


def _host_rows(setting: CentralSetting, host_registry: Any) -> list[dict[str, str]]:
    """Each connected host and whether it applies *setting*."""
    rows: list[dict[str, str]] = []
    for host_id in host_registry.online_host_ids():
        conn = host_registry.get(host_id)
        if conn is None:
            continue
        capabilities = conn.hello.capabilities
        applies = setting.capability in capabilities and (
            not setting.host_delivered or registry.CAP_CENTRAL_SETTINGS in capabilities
        )
        rows.append(
            {
                "host_id": host_id,
                "name": conn.hello.name,
                "status": "applies" if applies else "unsupported",
            }
        )
    return rows


def setting_payload(
    setting: CentralSetting, central: CentralSettings, host_registry: Any
) -> dict[str, Any]:
    """The admin view of one setting: its mode, value, pin and connected hosts."""
    mode, value, pin = central.current(setting)
    return {
        "name": setting.name,
        "title": setting.title,
        "description": setting.description,
        "value_type": setting.value_type,
        "modes": list(setting.modes),
        "mode": mode,
        "value": list(value) if isinstance(value, tuple) else value,
        "pinned": pin is not None,
        "pinned_reason": pin.reason if pin is not None else None,
        "applies": setting.applies,
        "stricter_locally": setting.stricter_locally,
        "allowed_values": list(setting.allowed_values)
        if setting.allowed_values is not None
        else None,
        "hosts": _host_rows(setting, host_registry),
    }


def create_central_settings_router(
    central: CentralSettings,
    auth_provider: AuthProvider | None = None,
    permission_store: PermissionStore | None = None,
) -> APIRouter:
    """Build the admin central settings router (mounted under ``/v1``)."""
    router = APIRouter()

    @router.get("/central-settings")
    async def list_central_settings(request: Request) -> dict[str, list[dict[str, Any]]]:
        """Every central setting whose release feature is on."""
        await _require_admin(request, auth_provider, permission_store)
        host_registry = request.app.state.host_registry
        return {
            "settings": [
                setting_payload(setting, central, host_registry)
                for setting in registry.SETTINGS
                if central.setting_enabled(setting)
            ]
        }

    @router.put("/central-settings/{name}")
    async def update_central_setting(
        name: str, body: CentralSettingUpdate, request: Request
    ) -> dict[str, Any]:
        """Set a setting's mode and value for every host and agent launched from now on."""
        await _require_admin(request, auth_provider, permission_store)
        actor = get_user_id(request, auth_provider)
        setting = registry.setting_named(name)
        if setting is None:
            raise HTTPException(status_code=404, detail=f"no central setting {name!r}")
        try:
            central.set_value(
                name,
                mode=body.mode,
                value=body.value,
                actor=actor,
                require_admin=permission_store is not None,
            )
        except UnknownSettingError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except PinnedSettingError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except InvalidSettingError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except StoreUnavailableError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        host_registry = request.app.state.host_registry
        push_to_online_hosts(central, host_registry)
        return setting_payload(setting, central, host_registry)

    return router
