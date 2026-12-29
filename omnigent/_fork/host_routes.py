"""Harness reporting, updates and ACP agents on the host router."""

from __future__ import annotations

import asyncio
import secrets
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from omnigent._fork.signin_hygiene import is_vendor_signin_url as is_vendor_signin_url
from omnigent._fork.signin_hygiene import require_ui_session as require_ui_session
from omnigent.acp_builtin_agents import MAX_ACP_SLUG_LENGTH, builtin_started_by
from omnigent.host.frames import (
    CAP_ACP_AGENTS,
    CAP_HARNESS_REPORT,
    HostAcpAgentsFrame,
    HostHarnessReportFrame,
    HostUpdateHarnessFrame,
    encode_host_frame,
    optional_str_bool_map,
)
from omnigent.onboarding.acp_auth import slugify
from omnigent.onboarding.harness_install import ui_install_key
from omnigent.server.auth import AuthProvider
from omnigent.server.host_registry import HostConnection, HostRegistry
from omnigent.server.routes._origin import require_trusted_origin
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


class AcpAgentRequest(BaseModel):
    """Request body for ``PUT /v1/hosts/{id}/acp-agents``: a new agent has no ``id``."""

    id: str | None = Field(default=None, max_length=MAX_ACP_SLUG_LENGTH)
    name: str = Field(default="", max_length=100)
    command: str = Field(max_length=4000)
    model: str | None = Field(default=None, max_length=200)
    env_passthrough: list[str] = Field(default_factory=list, max_length=32)


def _refuse_reserved_name(agent: dict[str, object]) -> None:
    """Refuse a new agent that New Chat would never offer, its id being the server's own."""
    from omnigent.server.fork_picker_agents import is_reserved_name

    slug = slugify(str(agent["name"]))
    # An agent that starts a built-in's program gets that agent's id, not its name's.
    if is_reserved_name(slug) and builtin_started_by(str(agent["command"])) is None:
        raise HTTPException(
            status_code=400,
            detail=(
                f'Omnigent has its own agent named "{slug}", so New Chat would not offer yours. '
                "Use another name."
            ),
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
        traffic. Every deployment may read why a harness can't start; the look-up of newer
        versions belongs to the updates, behind ``harness_install`` (checked per request).

        :param check_latest: Also look up each harness's newest published version.
        :returns: ``{"object": "harness_report", "host_id": ..., "harnesses": [...]}``,
            one row per harness with ``status`` and ``can_update``.
        :raises HTTPException: 404 when the look-up is disabled or the host is unknown, 403
            for a foreign host, 502 on a host failure. A host that predates the report
            answers 409 with code ``harness_report_unsupported``.
        """
        if check_latest:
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

    async def _acp_agents(
        request: Request, host_id: str, action: str, agent: dict[str, object] | None = None
    ) -> Any:
        """Have the host list, save or delete ACP agents; the server keeps none of it.

        A saved command runs on the host, so only its owner may ask, in the web UI.

        :raises HTTPException: 404 when disabled, 403 for a foreign host or a request without
            the web session, 400 when the host refuses the change, 502 when it fails. A host
            that predates this answers 409 with code ``acp_agents_unsupported``.
        """
        require_harness_install()
        host, conn = await _connected_owned_host(
            request=request,
            host_id=host_id,
            auth_provider=auth_provider,
            host_registry=host_registry,
            host_store=host_store,
        )
        require_ui_session(request, auth_provider)
        if CAP_ACP_AGENTS not in conn.hello.capabilities:
            return JSONResponse(
                status_code=409,
                content={
                    "code": "acp_agents_unsupported",
                    "detail": "this host is too old to change ACP agents; update omnigent there",
                },
            )
        if action == "save" and agent is not None and agent["id"] is None:
            _refuse_reserved_name(agent)
        result = await _send_host_request_and_wait(
            host_registry=host_registry,
            host_conn=conn,
            pending=conn.pending_harness_reports,
            build_frame=lambda request_id: HostAcpAgentsFrame(request_id, action, agent),
            timeout_s=_HARNESS_REPORT_TIMEOUT_S,
            action="the ACP agent request",
        )
        if result.get("status") != "ok":
            raise HTTPException(
                status_code=400 if result.get("status") == "refused" else 502,
                detail=result.get("error") or "the host could not change its ACP agents",
            )
        body = {"object": "acp_agents", "host_id": host.host_id, "agents": result.get("agents")}
        from omnigent._fork import acp_names

        # Before the reply, so that the harness names the web reads next include them.
        acp_names.record(host.host_id, body["agents"])
        if action != "list":
            from omnigent.server import fork_picker_agents

            configured, _ = await apply_harness_snapshot(host.host_id, conn, result)
            body["configured_harnesses"] = configured
            # New Chat is read again on this reply, before the host's next readiness report.
            await fork_picker_agents.seed_for_connection(conn)
        return body

    @router.get("/hosts/{host_id}/acp-agents")
    async def list_host_acp_agents(request: Request, host_id: str) -> Any:
        """List the ACP agents in the host's config."""
        return await _acp_agents(request, host_id, "list")

    @router.put("/hosts/{host_id}/acp-agents", dependencies=[Depends(require_trusted_origin)])
    async def save_host_acp_agent(request: Request, host_id: str, body: AcpAgentRequest) -> Any:
        """Add an ACP agent to the host's config, or change the one with ``id``."""
        return await _acp_agents(request, host_id, "save", body.model_dump())

    @router.delete(
        "/hosts/{host_id}/acp-agents/{agent_id}", dependencies=[Depends(require_trusted_origin)]
    )
    async def delete_host_acp_agent(request: Request, host_id: str, agent_id: str) -> Any:
        """Delete an ACP agent from the host's config."""
        return await _acp_agents(request, host_id, "delete", {"id": agent_id})
