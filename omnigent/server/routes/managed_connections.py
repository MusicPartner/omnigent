"""REST API for server-managed connections (``/v1/managed-connections``).

Keys are write-only: accepted on create and update, returned only masked. A
personal connection is visible to its creator; a shared one is created and
changed by server admins and is visible to every user, whose projects can bind
it. Reading and binding need no session rights, so a narrowly scoped API token
can manage connections for an external tool. The one route that returns a key,
``session-credential``, answers only the session's own runner on a person's own
host; a managed sandbox fetches the key through the launch-token broker.
``discover`` and ``test`` call the connection's gateway from the server, only for
origins the operator allows (``managed_connections.allowed_gateway_origins``).

``/v1/connection-passthrough-keys`` holds each person's own Archestra passthrough
keys: only the signed-in person sets, lists (masked) and deletes their own, and a
scoped connections token does not reach them.
"""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Depends, Query, Request, Response

from omnigent.errors import ErrorCode, OmnigentError
from omnigent.gateway_discovery import MODEL_TEST_APIS
from omnigent.managed_connections import GATEWAY_FIELDS, ManagedConnection, ManagedConnections
from omnigent.project_connections import connections_enabled
from omnigent.runner.identity import RUNNER_TUNNEL_TOKEN_HEADER, token_bound_runner_id
from omnigent.server.auth import AuthProvider, effective_admin, local_single_user_enabled
from omnigent.server.connection_session_sweep import (
    ConnectionChange,
    SweepResult,
    apply_connection_change,
)
from omnigent.server.managed_connection_broker import resolve_managed_connection
from omnigent.server.routes._auth_helpers import require_user
from omnigent.stores.permission_store import PermissionStore

#: Fields whose change sends a running session's harness to a stale key or endpoint;
#: the backend counts because an empty Archestra route means the model router.
_CREDENTIAL_FIELDS = frozenset(
    {"api_key", "budget_key", "gateway_url", "backend", "route", "auth_mode", "own_login"}
)


_SECRET_FIELDS = ("api_key", "budget_key")


def _changed_fields(
    before: ManagedConnection | None, after: ManagedConnection, body: dict[str, Any]
) -> set[str]:
    """The fields *body* actually changed: a key named in it, or a stored value that differs.

    :param before: The connection as stored before the update.
    :param after: The connection as stored after it.
    :param body: The request body.
    """
    changed = {field for field in _SECRET_FIELDS if field in body}
    if before is None:
        return changed | body.keys()
    return changed | {
        field
        for field in GATEWAY_FIELDS.difference(_SECRET_FIELDS)
        if getattr(before, field) != getattr(after, field)
    }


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

    async def _sweep(
        request: Request, change: ConnectionChange, connection_id: str
    ) -> dict[str, int]:
        """Restart or stop the sessions using the connection; the counts for the caller."""
        result = await apply_connection_change(
            change,
            conversation_store=connections.session_store,
            project_store=connections.project_store,
            host_registry=getattr(request.app.state, "host_registry", None),
            connection_id=connection_id,
        )
        return result.to_response()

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
        filled = await asyncio.to_thread(connections.fill_auto_models, created.id, user_id=user_id)
        return (filled or created).to_response()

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

    @router.get("/managed-connections/{connection_id}/session-credential")
    async def session_credential(
        request: Request,
        response: Response,
        connection_id: str,
        session: str = Query(max_length=128),
    ) -> dict[str, Any]:
        """The key for the runner of *session* on a person's own host.

        A managed sandbox uses the launch-token broker route instead. Here the
        caller proves twice who it is: its sign-in must be the session's owner,
        and its runner tunnel token must be the one the session is bound to, so
        no other process of the server can ask for the key. The broker's checks
        then apply: the session's own project binds the connection for the
        session's harness family, and the owner may use the connection.

        :returns: ``{"connected": true, "base_url", "models", "api_key", ...}``, or
            ``{"connected": false}`` when the session's project does not bind it.
        :raises OmnigentError: 403 when the caller is not the session's owner or runner.
        """
        response.headers["Cache-Control"] = "no-store"
        user_id = require_user(request, auth_provider)
        tunnel_token = (request.headers.get(RUNNER_TUNNEL_TOKEN_HEADER) or "").strip()
        sessions = connections.session_store
        if sessions is None:
            raise _not_found()
        conversation = await asyncio.to_thread(sessions.get_conversation, session)
        if (
            conversation is None
            or not tunnel_token
            or not conversation.runner_id
            or token_bound_runner_id(tunnel_token) != conversation.runner_id
        ):
            raise OmnigentError(
                "Only the session's own runner can fetch its connection",
                code=ErrorCode.FORBIDDEN,
            )
        owner = await asyncio.to_thread(sessions.get_session_owner, session, owner_only=True)
        if owner is None or (user_id is not None and user_id != owner):
            raise OmnigentError(
                "Only the session's own runner can fetch its connection",
                code=ErrorCode.FORBIDDEN,
            )
        payload = await resolve_managed_connection(
            owner,
            store=connections,
            connection_id=connection_id,
            session_id=session,
            host_id=conversation.host_id,
        )
        if payload is None:
            return {"connected": False}
        # A refusal (the owner has no passthrough key) carries its own ``connected: false``.
        return {"connected": True, "owner": owner, **payload}

    @router.patch("/managed-connections/{connection_id}")
    async def update_connection(
        request: Request, response: Response, connection_id: str, body: dict[str, Any]
    ) -> dict[str, Any]:
        """Change fields or keys; a key left out is kept, ``budget_key: null`` clears it."""
        response.headers["Cache-Control"] = "no-store"
        user_id = require_user(request, auth_provider)
        before = await asyncio.to_thread(connections.get, connection_id, user_id=user_id)
        updated = await asyncio.to_thread(
            connections.update,
            connection_id,
            body,
            user_id=user_id,
            is_admin=await _is_admin(user_id),
        )
        if updated is None:
            raise _not_found()
        # The web form sends every gateway field on each save: only a changed value counts.
        changed = _changed_fields(before, updated, body)
        if GATEWAY_FIELDS & changed:
            filled = await asyncio.to_thread(
                connections.fill_auto_models, connection_id, user_id=user_id
            )
            updated = filled or updated
        body_out = updated.to_response()
        if _CREDENTIAL_FIELDS & changed:
            body_out["sessions"] = await _sweep(
                request, ConnectionChange.KEY_CHANGED, connection_id
            )
        return body_out

    async def _sweep_own_login(
        request: Request, user_id: str | None, gateway_origin: str
    ) -> dict[str, int]:
        """Restart *user_id*'s idle sessions that send their passthrough key to *gateway_origin*.

        Only sessions of a family the connection runs on own login use the key; other
        people's sessions, and this person's sessions on the connection's key, are left alone.
        """
        total = SweepResult()
        for connection in await asyncio.to_thread(connections.list, user_id=user_id):
            if connection.gateway_origin != gateway_origin:
                continue
            for family in connection.own_login:
                total += await apply_connection_change(
                    ConnectionChange.KEY_CHANGED,
                    conversation_store=connections.session_store,
                    project_store=connections.project_store,
                    host_registry=getattr(request.app.state, "host_registry", None),
                    connection_id=connection.id,
                    family=family,
                    owned_by=(user_id,),
                )
        return total.to_response()

    @router.get("/connection-passthrough-keys")
    async def list_passthrough_keys(request: Request, response: Response) -> dict[str, Any]:
        """The caller's own passthrough keys, one per Archestra gateway origin; keys masked."""
        response.headers["Cache-Control"] = "no-store"
        user_id = require_user(request, auth_provider)
        found = await asyncio.to_thread(connections.passthrough_keys.list, user_id=user_id)
        return {"object": "list", "data": [key.to_response() for key in found]}

    @router.put("/connection-passthrough-keys")
    async def set_passthrough_key(
        request: Request, response: Response, body: dict[str, Any]
    ) -> dict[str, Any]:
        """Store or replace the caller's own passthrough key for a gateway.

        :param body: ``{"gateway_url": "https://gateway.example.com", "key": "<key>"}``.
        :returns: The masked entry, plus ``sessions``: the caller's sessions that used the old key.
        """
        response.headers["Cache-Control"] = "no-store"
        user_id = require_user(request, auth_provider)
        saved = await asyncio.to_thread(connections.passthrough_keys.set, body, user_id=user_id)
        return {
            **saved.to_response(),
            "sessions": await _sweep_own_login(request, user_id, saved.gateway_origin),
        }

    @router.delete("/connection-passthrough-keys/{key_id}")
    async def delete_passthrough_key(request: Request, key_id: str) -> dict[str, Any]:
        """Delete the caller's own passthrough key. Their idle sessions that used it restart
        and are refused on their next turn until a key is stored again."""
        user_id = require_user(request, auth_provider)
        removed = await asyncio.to_thread(
            connections.passthrough_keys.delete, key_id, user_id=user_id
        )
        if removed is None:
            raise OmnigentError("Passthrough key not found", code=ErrorCode.NOT_FOUND)
        return {
            "id": key_id,
            "object": "passthrough_key.deleted",
            "deleted": True,
            "sessions": await _sweep_own_login(request, user_id, removed.gateway_origin),
        }

    @router.post("/managed-connections/{connection_id}/discover")
    async def discover_models(
        request: Request, response: Response, connection_id: str
    ) -> dict[str, Any]:
        """List what the connection's gateway serves; sends no completion.

        :returns: ``{"models", "warnings", "unlisted", "suggested_defaults"}``; each
            model has its vendor family, wire API, capabilities and suited harnesses.
        """
        response.headers["Cache-Control"] = "no-store"
        user_id = require_user(request, auth_provider)
        found = await asyncio.to_thread(connections.discover, connection_id, user_id=user_id)
        if found is None:
            raise _not_found()
        return found

    @router.post("/managed-connections/{connection_id}/test")
    async def test_model(
        request: Request, response: Response, connection_id: str, body: dict[str, Any]
    ) -> dict[str, Any]:
        """Send one fixed prompt to one model; may cost tokens, so the caller confirms.

        :param body: ``{"model": "<id>", "api": "responses"|"chat"|"messages", "confirm": true}``.
            ``messages`` is the Anthropic call Claude Code makes.
        """
        response.headers["Cache-Control"] = "no-store"
        user_id = require_user(request, auth_provider)
        model, api = body.get("model"), body.get("api")
        if body.get("confirm") is not True:
            raise OmnigentError("A model test must be confirmed", code=ErrorCode.INVALID_INPUT)
        if not isinstance(model, str) or not model.strip() or len(model) > 128:
            raise OmnigentError("model must be a model id", code=ErrorCode.INVALID_INPUT)
        if api not in MODEL_TEST_APIS:
            raise OmnigentError(
                f"api must be one of {list(MODEL_TEST_APIS)}", code=ErrorCode.INVALID_INPUT
            )
        result = await asyncio.to_thread(
            connections.run_model_test, connection_id, model.strip(), api, user_id=user_id
        )
        if result is None:
            raise _not_found()
        return result

    @router.delete("/managed-connections/{connection_id}")
    async def delete_connection(request: Request, connection_id: str) -> dict[str, Any]:
        """Delete a connection. Its running sessions stop or restart (``sessions`` counts them);
        projects still bound to it refuse to start new ones."""
        user_id = require_user(request, auth_provider)
        deleted = await asyncio.to_thread(
            connections.delete,
            connection_id,
            user_id=user_id,
            is_admin=await _is_admin(user_id),
        )
        if not deleted:
            raise _not_found()
        return {
            "id": connection_id,
            "object": "managed_connection.deleted",
            "deleted": True,
            "sessions": await _sweep(request, ConnectionChange.DELETED, connection_id),
        }

    return router
