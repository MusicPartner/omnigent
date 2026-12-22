"""Admin routes for central settings.

``GET /v1/central-settings`` lists each setting with a host summary (counts and a capped list of
the hosts that cannot apply it). ``GET /v1/central-settings/{name}/hosts`` pages through every
host for one setting. ``PUT .../{name}`` changes a setting.

Settings whose release feature is off are neither listed nor changeable. A change is pushed at
once to connected hosts that advertise the capability; runners pick it up at their next launch.
Central settings assume one server replica: only hosts connected to the replica that saved a
change get it at once. Other replicas read it within the store's 30 s cache, and their hosts
get it when they next connect. Their launches re-read only rows that enforce a value, so a
replica that had none sees a first enforcement after another read there or a restart.
"""

from __future__ import annotations

import asyncio
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel

from omnigent._fork.central_settings import registry
from omnigent._fork.central_settings.host import push_to_online_hosts
from omnigent._fork.central_settings.host_status import (
    DEFAULT_PAGE_SIZE,
    FILTER_ALL,
    MAX_PAGE_SIZE,
    live_host_statuses,
    page_hosts,
    summarize_hosts,
)
from omnigent._fork.central_settings.registry import CentralSetting
from omnigent._fork.central_settings.state import (
    CentralSettings,
    InvalidSettingError,
    Pin,
    PinnedSettingError,
    StoreUnavailableError,
    UnknownSettingError,
)
from omnigent.server.auth import AuthProvider
from omnigent.server.routes._auth_helpers import get_user_id
from omnigent.server.routes.sharing import _require_admin
from omnigent.stores.permission_store import PermissionStore

# An older web page fails on a type it does not know, so a page names the types it shows and
# one that names none gets these.
_FIRST_VALUE_TYPES = ("bool", "string_list")


class CentralSettingUpdate(BaseModel):
    """Body of ``PUT /v1/central-settings/{name}``; ``value`` is typed by the setting."""

    mode: str
    value: object


def setting_payload(
    setting: CentralSetting, current: tuple[str, Any, Pin | None], host_registry: Any
) -> dict[str, Any]:
    """The admin view of one setting: its *current* mode, value and pin, and its hosts."""
    mode, value, pin = current
    return {
        "name": setting.name,
        "title": setting.title,
        "description": setting.description,
        "value_type": setting.value_type.name,
        "modes": list(setting.modes),
        "mode": mode,
        "value": list(value) if isinstance(value, tuple) else value,
        "pinned": pin is not None,
        "pinned_source": pin.source if pin is not None else None,
        "pinned_key": pin.key if pin is not None else None,
        "applies": setting.applies,
        "stricter_locally": setting.stricter_locally,
        "allowed_values": list(setting.allowed_values)
        if setting.allowed_values is not None
        else None,
        **setting.value_type.admin_fields(),
        "host_summary": summarize_hosts(live_host_statuses(setting, host_registry)),
    }


def create_central_settings_router(
    central: CentralSettings,
    auth_provider: AuthProvider | None = None,
    permission_store: PermissionStore | None = None,
) -> APIRouter:
    """Build the admin central settings router (mounted under ``/v1``)."""
    router = APIRouter()

    @router.get("/central-settings")
    async def list_central_settings(
        request: Request, value_type: Annotated[tuple[str, ...], Query()] = _FIRST_VALUE_TYPES
    ) -> dict[str, list[dict[str, Any]]]:
        """Every available central setting of the asked types, each with its host summary."""
        await _require_admin(request, auth_provider, permission_store)
        host_registry = request.app.state.host_registry
        enabled = [
            setting
            for setting in registry.settings()
            if central.setting_enabled(setting) and setting.value_type.name in value_type
        ]
        # A cache miss reads the database; keep it off the event loop.
        currents = await asyncio.to_thread(lambda: [central.current(each) for each in enabled])
        return {
            "settings": [
                setting_payload(setting, current, host_registry)
                for setting, current in zip(enabled, currents, strict=True)
            ]
        }

    @router.get("/central-settings/{name}/hosts")
    async def list_central_setting_hosts(
        name: str,
        request: Request,
        status: Literal["all", "applies", "unsupported"] = FILTER_ALL,
        q: str = Query("", max_length=200),
        offset: int = Query(0, ge=0),
        limit: int = Query(DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE),
    ) -> dict[str, Any]:
        """One page of the hosts a setting applies to, filtered by status and by name."""
        await _require_admin(request, auth_provider, permission_store)
        setting = registry.setting_named(name)
        if setting is None or not central.setting_enabled(setting):
            raise HTTPException(status_code=404, detail=f"no central setting {name!r}")
        statuses = live_host_statuses(setting, request.app.state.host_registry)
        hosts, total = page_hosts(statuses, status=status, query=q, offset=offset, limit=limit)
        return {
            "name": setting.name,
            "total": total,
            "offset": offset,
            "limit": limit,
            "hosts": [row.to_wire() for row in hosts],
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

        def save() -> tuple[str, Any, Pin | None]:
            central.set_value(
                name,
                mode=body.mode,
                value=body.value,
                actor=actor,
                require_admin=permission_store is not None,
            )
            return central.current(setting)

        try:
            # The write takes the database write lock; keep it off the event loop.
            current = await asyncio.to_thread(save)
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
        return setting_payload(setting, current, host_registry)

    return router
