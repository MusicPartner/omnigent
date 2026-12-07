"""REST API for server-managed connections (``/v1/managed-connections``).

Keys are write-only: accepted on create and update, returned only masked. A
personal connection is visible to its creator; a shared one is created and
changed by server admins and is visible to every user, whose projects can bind
it. Reading and binding need no session rights, so a narrowly scoped API token
can manage connections for an external tool.
"""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Depends, Request, Response

from omnigent.errors import ErrorCode, OmnigentError
from omnigent.managed_connections import ManagedConnections
from omnigent.project_connections import connections_enabled
from omnigent.server.auth import AuthProvider, effective_admin, local_single_user_enabled
from omnigent.server.routes._auth_helpers import require_user
from omnigent.stores.permission_store import PermissionStore


def _not_found() -> OmnigentError:
    return OmnigentError("Connection not found", code=ErrorCode.NOT_FOUND)


def create_managed_connections_router(
    connections: ManagedConnections,
    auth_provider: AuthProvider | None,
    permission_store: PermissionStore | None,
) -> APIRouter:
    """Build the router.

    :param connections: The connection service.
    :param auth_provider: Identifies the caller; ``None`` disables auth.
    :param permission_store: Answers admin checks; ``None`` makes every caller an admin,
        as in a single-user deployment.
    """

    def _require_enabled(request: Request) -> None:
        # The routes exist only while the ``project_connections`` release flag is on.
        if not connections_enabled(request):
            raise _not_found()

    router = APIRouter(dependencies=[Depends(_require_enabled)])

    async def _is_admin(user_id: str | None) -> bool:
        if permission_store is None or local_single_user_enabled() or user_id is None:
            return True
        return effective_admin(await asyncio.to_thread(permission_store.is_admin, user_id))

    @router.get("/managed-connections")
    async def list_connections(request: Request, response: Response) -> dict[str, Any]:
        """The caller's own connections and every shared one; keys masked."""
        response.headers["Cache-Control"] = "no-store"
        user_id = require_user(request, auth_provider)
        found = await asyncio.to_thread(connections.list, user_id=user_id)
        return {"object": "list", "data": [c.to_response() for c in found]}

    @router.post("/managed-connections")
    async def create_connection(
        request: Request, response: Response, body: dict[str, Any]
    ) -> dict[str, Any]:
        """Create a connection.

        :param body: ``name``, ``gateway_url`` and ``api_key`` are required; optional
            ``backend``, ``route``, ``models``, ``harnesses``, ``budget_key`` and
            ``shared`` (admins only).
        """
        response.headers["Cache-Control"] = "no-store"
        user_id = require_user(request, auth_provider)
        created = await asyncio.to_thread(
            connections.create, body, user_id=user_id, allow_shared=await _is_admin(user_id)
        )
        return created.to_response()

    @router.get("/managed-connections/{connection_id}")
    async def get_connection(
        request: Request, response: Response, connection_id: str
    ) -> dict[str, Any]:
        """One visible connection; keys masked."""
        response.headers["Cache-Control"] = "no-store"
        user_id = require_user(request, auth_provider)
        found = await asyncio.to_thread(connections.get, connection_id, user_id=user_id)
        if found is None:
            raise _not_found()
        return found.to_response()

    @router.patch("/managed-connections/{connection_id}")
    async def update_connection(
        request: Request, response: Response, connection_id: str, body: dict[str, Any]
    ) -> dict[str, Any]:
        """Change fields or keys; a key left out is kept, ``budget_key: null`` clears it."""
        response.headers["Cache-Control"] = "no-store"
        user_id = require_user(request, auth_provider)
        updated = await asyncio.to_thread(
            connections.update,
            connection_id,
            body,
            user_id=user_id,
            is_admin=await _is_admin(user_id),
        )
        if updated is None:
            raise _not_found()
        return updated.to_response()

    @router.delete("/managed-connections/{connection_id}")
    async def delete_connection(request: Request, connection_id: str) -> dict[str, Any]:
        """Delete a connection. Projects still bound to it refuse to start sessions."""
        user_id = require_user(request, auth_provider)
        deleted = await asyncio.to_thread(
            connections.delete,
            connection_id,
            user_id=user_id,
            is_admin=await _is_admin(user_id),
        )
        if not deleted:
            raise _not_found()
        return {"id": connection_id, "object": "managed_connection.deleted", "deleted": True}

    return router
