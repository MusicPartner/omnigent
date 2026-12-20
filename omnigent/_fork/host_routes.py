"""Harness reporting and updates on the host router."""

from __future__ import annotations

import asyncio
import secrets
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from omnigent._fork.signin_hygiene import is_vendor_signin_url as is_vendor_signin_url
from omnigent._fork.signin_hygiene import require_ui_session as require_ui_session
from omnigent.host.frames import (
    CAP_HARNESS_REPORT,
    HostHarnessReportFrame,
    HostUpdateHarnessFrame,
    encode_host_frame,
    optional_str_bool_map,
)
from omnigent.onboarding.harness_install import ui_install_key
from omnigent.server.auth import AuthProvider
from omnigent.server.host_registry import HostConnection, HostRegistry
from omnigent.stores.host_store import HostStore

# The report reads local versions and cached latest versions; a stalled host
# should fail the request well before a full install would.
_HARNESS_REPORT_TIMEOUT_S = 60.0
# Task-name prefix marking an in-flight harness update in ``inflight_installs``,
# so the install route can tell an update apart from an install.
HARNESS_UPDATE_TASK_PREFIX = "harness-update:"


def reject_conflicting_update(existing: asyncio.Task[dict[str, Any]] | None) -> None:
    if existing is not None and existing.get_name().startswith(HARNESS_UPDATE_TASK_PREFIX):
        raise HTTPException(
            status_code=409, detail="an update is already running for this harness"
        )


class UpdateHarnessRequest(BaseModel):
    """Request body for ``POST /v1/hosts/{id}/harnesses/{harness}/update``.

    :param force: Update even while sessions are running on the host.
    """

    force: bool = False


async def _send_host_request_and_wait(
    *,
    host_registry: HostRegistry,
    host_conn: HostConnection,
    pending: dict[str, asyncio.Future[dict[str, Any]]],
    build_frame: Callable[[str], Any],
    timeout_s: float,
    action: str,
) -> dict[str, Any]:
    """Send one host request frame and await the reply future it resolves.

    The host's tunnel loop resolves ``pending[request_id]`` when the matching
    result frame arrives; the entry is removed on every exit path.

    :param build_frame: Builds the outbound frame from the generated request id.
    :param action: Human phrase for timeout messages, e.g. ``"harness report"``.
    :raises HTTPException: 502 when the connection drops, 504 on timeout.
    """
    request_id = secrets.token_hex(8)
    future: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
    pending[request_id] = future
    try:
        try:
            host_registry.send_text(host_conn, encode_host_frame(build_frame(request_id)))
        except ConnectionError as exc:
            raise HTTPException(
                status_code=502,
                detail=f"host '{host_conn.host_id}' connection lost",
            ) from exc
        try:
            return await asyncio.wait_for(future, timeout=timeout_s)
        except TimeoutError as exc:
            raise HTTPException(
                status_code=504,
                detail=(
                    f"host '{host_conn.host_id}' did not respond to {action} "
                    f"within {timeout_s:.0f}s"
                ),
            ) from exc
    finally:
        pending.pop(request_id, None)


async def _proxy_harness_report(
    *, host_registry: HostRegistry, host_conn: HostConnection, check_latest: bool
) -> dict[str, Any]:
    """Ask a host for its per-harness version report (see ``host.harness_report``)."""
    return await _send_host_request_and_wait(
        host_registry=host_registry,
        host_conn=host_conn,
        pending=host_conn.pending_harness_reports,
        build_frame=lambda request_id: HostHarnessReportFrame(
            request_id=request_id, check_latest=check_latest
        ),
        timeout_s=_HARNESS_REPORT_TIMEOUT_S,
        action="harness report",
    )


async def _proxy_update_harness(
    *, host_registry: HostRegistry, host_conn: HostConnection, harness: str, force: bool
) -> dict[str, Any]:
    """Ask a host to upgrade one harness CLI and verify it (``host.update_harness``)."""
    from omnigent.server.routes.hosts import _INSTALL_HARNESS_TIMEOUT_S

    return await _send_host_request_and_wait(
        host_registry=host_registry,
        host_conn=host_conn,
        pending=host_conn.pending_harness_updates,
        build_frame=lambda request_id: HostUpdateHarnessFrame(
            request_id=request_id, harness=harness, force=force
        ),
        timeout_s=_INSTALL_HARNESS_TIMEOUT_S,
        action="update_harness",
    )


def register_harness_routes(
    router: APIRouter,
    *,
    auth_provider: AuthProvider | None,
    host_registry: HostRegistry,
    host_store: HostStore,
    require_harness_install: Callable[[], None],
    apply_harness_snapshot: Callable[
        [str, HostConnection, dict[str, Any]],
        Awaitable[tuple[dict[str, Any] | None, dict[str, Any] | None]],
    ],
) -> None:
    """Share the install gate and readiness snapshot with the install route."""
    from omnigent.server.routes.hosts import _connected_owned_host

    @router.get("/hosts/{host_id}/harnesses/report")
    async def get_host_harness_report(
        request: Request, host_id: str, check_latest: bool = False
    ) -> Any:
        """
        Report each harness's installed and minimum version on a host.

        Installed versions are read locally on the host. Latest versions are looked
        up only when ``check_latest`` is set, so opening the page sends no registry
        traffic. Gated behind ``harness_install`` (checked per request, so the route
        is dark while the flag is off).

        :param check_latest: Also look up each harness's newest published version.
        :returns: ``{"object": "harness_report", "host_id": ..., "harnesses": [...]}``,
            one row per harness with ``status`` and ``can_update``.
        :raises HTTPException: 404 when disabled or the host is unknown, 403 for a
            foreign host, 502 on a host failure. A host that predates the report
            answers 409 with code ``harness_report_unsupported``.
        """
        require_harness_install()
        host, conn = await _connected_owned_host(
            request=request,
            host_id=host_id,
            auth_provider=auth_provider,
            host_registry=host_registry,
            host_store=host_store,
        )
        if CAP_HARNESS_REPORT not in conn.hello.capabilities:
            return JSONResponse(
                status_code=409,
                content={
                    "code": "harness_report_unsupported",
                    "detail": "this host predates the harness report; update omnigent there",
                },
            )
        result = await _proxy_harness_report(
            host_registry=host_registry, host_conn=conn, check_latest=check_latest
        )
        if result.get("status") != "ok":
            raise HTTPException(
                status_code=502, detail=result.get("error") or "harness report failed"
            )
        return {
            "object": "harness_report",
            "host_id": host.host_id,
            "harnesses": result.get("harnesses") or [],
        }

    @router.post("/hosts/{host_id}/harnesses/{harness}/update")
    async def update_host_harness(
        request: Request,
        host_id: str,
        harness: str,
        body: UpdateHarnessRequest | None = None,
    ) -> Any:
        """
        Upgrade one harness CLI on a host and verify the installed version advanced.

        Refused with 409 ``sessions_running`` while sessions run on the host unless
        ``force`` is set. The host decides whether the harness is updatable, so a
        plugin harness the server does not know still works. Registers in the same
        per-harness in-flight map as the install route, so an install and an update
        of one CLI cannot run together.

        :raises HTTPException: 404 when disabled or the host is unknown, 400 when the
            host reports the harness cannot be updated from the UI, 403 for a foreign
            host, 409 when busy, already running, or the host predates the report,
            502 when the upgrade fails.
        """
        require_harness_install()
        host, conn = await _connected_owned_host(
            request=request,
            host_id=host_id,
            auth_provider=auth_provider,
            host_registry=host_registry,
            host_store=host_store,
        )
        if CAP_HARNESS_REPORT not in conn.hello.capabilities:
            raise HTTPException(
                status_code=409,
                detail="this host does not support harness updates; update omnigent on the host",
            )
        # Same key and guard as the install route: one npm install per CLI family at a time.
        install_key = ui_install_key(harness) or harness
        if install_key in conn.inflight_installs:
            raise HTTPException(
                status_code=409,
                detail="an install or update is already running for this harness",
            )
        task = asyncio.create_task(
            _proxy_update_harness(
                host_registry=host_registry,
                host_conn=conn,
                harness=harness,
                force=body is not None and body.force,
            ),
            name=f"{HARNESS_UPDATE_TASK_PREFIX}{install_key}",
        )
        conn.inflight_installs[install_key] = task
        task.add_done_callback(lambda _t: conn.inflight_installs.pop(install_key, None))
        result = await asyncio.shield(task)
        status = result.get("status")
        if status == "unsupported":
            raise HTTPException(
                status_code=400,
                detail=f"harness {harness!r} cannot be updated from the UI",
            )
        if status == "busy":
            return JSONResponse(
                status_code=409,
                content={
                    "code": "sessions_running",
                    "running_sessions": result.get("running_sessions"),
                    "detail": "sessions are running on this host; retry with force to update",
                },
            )
        if status not in ("ok", "noop"):
            raise HTTPException(
                status_code=502,
                detail=f"host update failed: {result.get('error') or 'unknown error'}",
            )
        updated_gateway = optional_str_bool_map(result, "gateway_inference")
        if updated_gateway is not None:
            host_registry.record_gateway_inference(host.host_id, updated_gateway)
        updated_configured, updated_accounts = await apply_harness_snapshot(
            host.host_id, conn, result
        )
        return {
            "object": "harness_update",
            "harness": harness,
            "status": status,
            "version_before": result.get("version_before"),
            "version_after": result.get("version_after"),
            "configured_harnesses": updated_configured,
            "harness_accounts": updated_accounts,
        }
