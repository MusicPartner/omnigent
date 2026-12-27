"""Project connection routes, mounted beside the projects router by the fork server seam.

``PUT``/``DELETE`` ``/projects/{id}/connections/{family}`` bind or clear a
project's managed connection. The whole feature answers 404 while the
``project_connections`` release feature is off.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from types import ModuleType
from typing import Any, overload

from fastapi import APIRouter, Request, Response
from fastapi.routing import APIRoute

from omnigent.entities import Project
from omnigent.entities.conversation import Conversation
from omnigent.errors import ErrorCode, OmnigentError
from omnigent.gateway_models import FAMILY_LABELS
from omnigent.project_connections import (
    CONNECTIONS_KEY,
    KEEP_STORED_CONNECTIONS,
    ProjectConnection,
    ProjectConnectionError,
    connections_enabled,
    connections_from_config,
    refuse_new_host_binding,
    with_connection,
    without_connection,
)
from omnigent.server.auth import AuthProvider
from omnigent.server.connection_session_sweep import (
    ConnectionChange,
    SweepResult,
    apply_connection_change,
    rebind_waiting_sessions,
    replace_sessions_without_connection,
    sessions_on_connection,
)
from omnigent.server.session_orchestration import require_named_source_private
from omnigent.stores.conversation_store import ConversationStore
from omnigent.stores.permission_store import PermissionStore
from omnigent.stores.project_store import ProjectStore


def _require_bindable(
    request: Request, connection_id: str, family: str, user_id: str | None
) -> None:
    """Refuse a binding to a managed connection the caller cannot see or the family cannot use."""
    service = getattr(request.app.state, "managed_connections_store", None)
    connection = service.get(connection_id, user_id=user_id) if service is not None else None
    if connection is None:
        raise ProjectConnectionError(
            "This model connection no longer exists, or you can't use it."
        )
    if family not in connection.harnesses:
        raise ProjectConnectionError(
            f"This model connection doesn't allow {FAMILY_LABELS[family]} sessions."
        )


def _binding(config: dict[str, Any] | None, family: str) -> ProjectConnection | None:
    """The binding *config* has for *family*, or ``None``."""
    try:
        return connections_from_config(config).get(family)
    except ProjectConnectionError:
        return None


async def sweep_dropped_binding(
    request: Request,
    *,
    conversation_store: ConversationStore | None,
    project_store: ProjectStore,
    project_id: str,
    old_config: dict[str, Any] | None,
    family: str,
    new: ProjectConnection | None,
) -> SweepResult | None:
    """Restart or stop the sessions of a managed binding a change removed or replaced.

    A new managed binding takes over the sessions that lost theirs earlier. When the family
    becomes enforced, terminal sessions that run without the connection are marked too.

    :param old_config: The project's config before the change.
    :param family: The harness family whose binding changed.
    :param new: The family's binding after the change, or ``None`` when cleared.
    :returns: The sweep, or ``None`` when no managed binding was dropped.
    """
    if conversation_store is None:
        return None
    dropped = _binding(old_config, family)
    if new is not None and new.enforce and not (dropped is not None and dropped.enforce):
        await replace_sessions_without_connection(conversation_store, project_id, family)
    if dropped is None or not dropped.managed:
        if new is not None and new.managed:
            await rebind_waiting_sessions(conversation_store, project_store, project_id, family)
        return None
    if new is not None and new.connection_id == dropped.connection_id:
        return None
    return await apply_connection_change(
        ConnectionChange.UNBOUND if new is None else ConnectionChange.REPLACED,
        conversation_store=conversation_store,
        project_store=project_store,
        host_registry=getattr(request.app.state, "host_registry", None),
        connection_id=str(dropped.connection_id),
        project_id=project_id,
        family=family,
        enforced=dropped.enforce,
    )


async def plan_project_patch_sweep(
    request: Request,
    conversation_store: ConversationStore | None,
    project_store: ProjectStore,
    project_id: str,
    user_id: str | None,
) -> Callable[[Project, dict[str, Any]], Coroutine[Any, Any, dict[str, Any]]]:
    """Read the project before a ``PATCH``; the returned call sweeps the bindings it dropped.

    The call takes the updated project and the route's response, and returns the
    response with ``connection_sessions`` added when any session was affected.
    """
    before = (
        await asyncio.to_thread(project_store.get, project_id, user_id=user_id)
        if connections_enabled(request)
        else None
    )
    old_config = before.config if before is not None else None

    async def sweep(project: Project, response: dict[str, Any]) -> dict[str, Any]:
        if not connections_enabled(request):
            return response
        try:
            old, new = connections_from_config(old_config), connections_from_config(project.config)
        except ProjectConnectionError:
            return response
        total: SweepResult | None = None
        for family in {**old, **new}:
            if old.get(family) == new.get(family):
                continue
            swept = await sweep_dropped_binding(
                request,
                conversation_store=conversation_store,
                project_store=project_store,
                project_id=project_id,
                old_config=old_config,
                family=family,
                new=new.get(family),
            )
            if swept is not None:
                total = swept if total is None else total + swept
        if total is not None:
            response["connection_sessions"] = total.to_response()
        return response

    return sweep


async def plan_project_delete_sweep(
    request: Request,
    conversation_store: ConversationStore | None,
    project_store: ProjectStore,
    project_id: str,
    user_id: str | None,
) -> Callable[[], Coroutine[Any, Any, None]]:
    """Read the sessions on the project's managed connections; the returned call sweeps them.

    The delete unfiles the sessions, so they are read first and swept once the
    delete has committed: a refused delete changes nothing. An enforced session is
    stopped; the others restart on the host's own login.
    """
    planned: list[tuple[str, ProjectConnection, list[Conversation]]] = []
    if conversation_store is not None and connections_enabled(request):
        project = await asyncio.to_thread(project_store.get, project_id, user_id=user_id)
        try:
            bindings = connections_from_config(project.config) if project is not None else {}
        except ProjectConnectionError:
            bindings = {}
        for family, binding in bindings.items():
            if binding.managed:
                sessions = await asyncio.to_thread(
                    sessions_on_connection,
                    conversation_store,
                    str(binding.connection_id),
                    project_id=project_id,
                )
                planned.append((family, binding, sessions))

    async def sweep() -> None:
        for family, binding, sessions in planned:
            await apply_connection_change(
                ConnectionChange.PROJECT_DELETED,
                conversation_store=conversation_store,
                project_store=project_store,
                host_registry=getattr(request.app.state, "host_registry", None),
                connection_id=str(binding.connection_id),
                project_id=project_id,
                family=family,
                enforced=binding.enforce,
                sessions=sessions,
            )

    return sweep


@overload
async def project_config_to_store(
    request: Request,
    project_store: ProjectStore,
    user_id: str | None,
    config: dict[str, Any],
    project_id: str | None = None,
) -> dict[str, Any]: ...


@overload
async def project_config_to_store(
    request: Request,
    project_store: ProjectStore,
    user_id: str | None,
    config: None,
    project_id: str | None = None,
) -> None: ...


async def project_config_to_store(
    request: Request,
    project_store: ProjectStore,
    user_id: str | None,
    config: dict[str, Any] | None,
    project_id: str | None = None,
) -> dict[str, Any] | None:
    """The config a project create or ``PATCH`` stores, with its connections checked.

    A ``PATCH`` whose config omits ``connections`` keeps the stored ones, so a
    client holding an older copy of the config never drops a binding; naming the
    key replaces them, and ``"connections": null`` clears them. While the
    feature is off the project is not read here; the store keeps the stored
    connections. While it
    is on, the connections are validated and every binding the request adds or
    changes must be a managed connection the caller may bind. A stored binding to
    the host's own harness configuration may be sent back unchanged.

    :param user_id: The caller, who owns the project.
    :param config: The request's ``config``; ``None`` leaves the config unchanged.
    :param project_id: The project a ``PATCH`` changes; ``None`` for a create.
    :raises ProjectConnectionError: On a malformed connection or an unbindable managed one.
    """
    if config is None:
        return None
    enabled = connections_enabled(request)
    KEEP_STORED_CONNECTIONS.set(config if not enabled and CONNECTIONS_KEY not in config else None)
    if not enabled:
        # No project read: the store keeps the stored connections when it writes.
        if config.get(CONNECTIONS_KEY, 0) is None:
            return {key: value for key, value in config.items() if key != CONNECTIONS_KEY}
        return config
    stored: dict[str, Any] = {}
    if project_id is not None:
        current = await asyncio.to_thread(project_store.get, project_id, user_id=user_id)
        stored = dict(current.config or {}) if current is not None else {}
    if CONNECTIONS_KEY not in config:
        if stored.get(CONNECTIONS_KEY) is not None:
            config = {**config, CONNECTIONS_KEY: stored[CONNECTIONS_KEY]}
        return config
    if config[CONNECTIONS_KEY] is None:
        return {key: value for key, value in config.items() if key != CONNECTIONS_KEY}
    if connections_enabled(request):
        requested = connections_from_config(config)
        try:
            before = connections_from_config(stored)
        except ProjectConnectionError:
            before = {}
        for family, connection in requested.items():
            if not connection.managed:
                refuse_new_host_binding(stored, family, config[CONNECTIONS_KEY][family])
            elif before.get(family) != connection:
                await asyncio.to_thread(
                    _require_bindable, request, str(connection.connection_id), family, user_id
                )
    return config


class _ConnectionRoute(APIRoute):
    """Answer 404 while ``project_connections`` is off, before the body is parsed."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handler = super().get_route_handler()

        async def connection_handler(request: Request) -> Response:
            if not connections_enabled(request):
                raise OmnigentError("Project connections are disabled", code=ErrorCode.NOT_FOUND)
            return await handler(request)

        return connection_handler


def build_connections_router(
    module: ModuleType,
    project_store: ProjectStore,
    auth_provider: AuthProvider | None,
    conversation_store: ConversationStore | None,
    permission_store: PermissionStore | None,
) -> APIRouter:
    """Build the connection routes for the projects router of *module*.

    :param module: ``omnigent.server.routes.projects``, for its response and auth helpers.
    :param project_store: The store backing project persistence.
    :param auth_provider: Identifies the requesting user; ``None`` in single-user mode.
    :param conversation_store: Resolves the calling session an agent tool names.
    :param permission_store: Checks whether that session is shared with edit access.
    """
    router = APIRouter(route_class=_ConnectionRoute)

    async def _require_private_source(request: Request, user_id: str | None) -> None:
        """Refuse an agent-tool write whose calling session is shared with edit access."""
        if conversation_store is not None:
            await asyncio.to_thread(
                require_named_source_private,
                request,
                user_id,
                conversation_store,
                permission_store,
            )

    async def _change_connection(
        request: Request, project_id: str, family: str, raw: object | None
    ) -> dict[str, Any]:
        """Set (*raw*) or clear (``None``) one harness family's connection."""
        user_id = module.require_user(request, auth_provider)
        await _require_private_source(request, user_id)
        current = await asyncio.to_thread(project_store.get, project_id, user_id=user_id)
        if current is None:
            raise OmnigentError("Project not found", code=ErrorCode.NOT_FOUND)
        config = (
            without_connection(current.config, family)
            if raw is None
            else with_connection(current.config, family, raw)
        )
        bound = connections_from_config(config).get(family) if raw is not None else None
        if bound is not None and bound.managed:
            await asyncio.to_thread(
                _require_bindable, request, str(bound.connection_id), family, user_id
            )
        project = await asyncio.to_thread(
            project_store.update, project_id, user_id=user_id, config=config
        )
        if project is None:
            raise OmnigentError("Project not found", code=ErrorCode.NOT_FOUND)
        module.announce_projects_changed(user_id)
        response = module._to_response(project)
        sweep = await sweep_dropped_binding(
            request,
            conversation_store=conversation_store,
            project_store=project_store,
            project_id=project_id,
            old_config=current.config,
            family=family,
            new=bound,
        )
        if sweep is not None:
            response["connection_sessions"] = sweep.to_response()
        return response

    @router.put("/projects/{project_id}/connections/{family}")
    async def set_project_connection(
        request: Request, project_id: str, family: str, body: dict[str, Any]
    ) -> dict[str, Any]:
        """Bind the project to a managed connection for one harness family.

        :param family: ``claude``, ``codex`` or ``copilot``.
        :param body: ``{"source": "managed", "connection_id": "<id>"}``, plus optional
            ``enforce`` (default true). Keys are never accepted. A stored binding to the
            host's own harness configuration may be sent back unchanged.
        :returns: The updated project.
        :raises OmnigentError: 404 for an unknown project, 400 for a malformed connection.
        """
        return await _change_connection(request, project_id, family, body)

    @router.delete("/projects/{project_id}/connections/{family}")
    async def clear_project_connection(
        request: Request, project_id: str, family: str
    ) -> dict[str, Any]:
        """Remove the project's connection for one harness family (idempotent)."""
        return await _change_connection(request, project_id, family, None)

    return router
