"""REST API for server-managed connections (``/v1/managed-connections``).

Keys are write-only: accepted on create and update, returned only masked. A
personal connection is visible to its creator; a shared one is created and
changed by server admins and is visible to every user, whose projects can bind
it. Reading and binding need no session rights, so a narrowly scoped API token
can manage connections for an external tool. The one route that returns a key,
``session-credential``, answers only the session's own runner on a person's own
host; a managed sandbox fetches the key through the launch-token broker.
``discover`` and ``test`` call the connection's gateway from the server, only for
origins the operator allows (``managed_connections.allowed_gateway_origins``) and a
limited number of times a minute for each user.
"""

from __future__ import annotations

import asyncio
from collections import defaultdict, deque
from time import monotonic
from typing import Any

from fastapi import APIRouter, Depends, Query, Request, Response

from omnigent.errors import ErrorCode, OmnigentError, RateLimitedError
from omnigent.gateway_discovery import MODEL_TEST_APIS
from omnigent.managed_connections import (
    GATEWAY_FIELDS,
    SECRET_FIELDS,
    ConnectionSecrets,
    ManagedConnection,
    ManagedConnectionError,
    ManagedConnections,
    without_auth_mode,
)
from omnigent.project_connections import connections_enabled, owning_session
from omnigent.runner.identity import RUNNER_TUNNEL_TOKEN_HEADER, token_bound_runner_id
from omnigent.runner.routing import routing_host_id
from omnigent.server.auth import AuthProvider, effective_admin, local_single_user_enabled
from omnigent.server.connection_session_sweep import (
    ConnectionChange,
    SweepResult,
    apply_connection_change,
    sessions_on_connection,
)
from omnigent.server.managed_connection_broker import resolve_managed_connection
from omnigent.server.routes._auth_helpers import require_user
from omnigent.stores.permission_store import PermissionStore

#: Fields whose change sends every running session's harness to a stale key or endpoint;
#: the backend counts because an empty Archestra route means the model router.
_ENDPOINT_FIELDS = frozenset({"gateway_url", "backend", "route", "budget_key"})


def _changed_fields(
    before: ConnectionSecrets | None, after: ManagedConnection, body: dict[str, Any]
) -> set[str]:
    """The stored values changed by *body*, including write-only keys.

    :param before: The connection as stored before the update.
    :param after: The connection as stored after it.
    :param body: The request body, without ``auth_mode`` (see ``without_auth_mode``).
    """
    if before is None:
        return set(body)
    return {
        field
        for field in SECRET_FIELDS
        if field in body and (body[field] or "") != (getattr(before, field) or "")
    } | {
        field
        for field in GATEWAY_FIELDS.difference(SECRET_FIELDS)
        if getattr(before.connection, field) != getattr(after, field)
    }


def families_to_restart(
    before: ManagedConnection | None, after: ManagedConnection, changed: set[str]
) -> set[str] | None:
    """The harness families whose running sessions hold a stale key after an update.

    A new passthrough key reaches only the passthrough families and a new inference API
    key only the others; a family moved between the two changes key as well.

    :param changed: The changed fields, from :func:`_changed_fields`.
    :returns: The families, or ``None`` for every session of the connection (its
        gateway, backend or route changed).
    """
    if before is None or _ENDPOINT_FIELDS & changed:
        return None
    families: set[str] = set()
    if "api_key" in changed:
        families.update(before.inference_families, after.inference_families)
    if "passthrough_key" in changed:
        families.update(before.passthrough_families, after.passthrough_families)
    if "passthrough_families" in changed:
        families.update(set(before.passthrough_families) ^ set(after.passthrough_families))
    return families


def _not_found() -> OmnigentError:
    return OmnigentError("Connection not found", code=ErrorCode.NOT_FOUND)


#: Discover and test calls per user and server process: each one makes the server call a
#: gateway, and a test spends the connection's tokens.
_GATEWAY_CALLS_PER_MINUTE = 20


def _count_gateway_call(recent: deque[float]) -> None:
    """Add a call to a user's *recent* ones.

    :raises RateLimitedError: The user made the allowed calls within the last minute.
    """
    now = monotonic()
    while recent and now - recent[0] >= 60:
        recent.popleft()
    if len(recent) >= _GATEWAY_CALLS_PER_MINUTE:
        raise RateLimitedError(
            "Too many model discoveries and tests; try again in a moment",
            retry_after_s=recent[0] + 60 - now,
        )
    recent.append(now)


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
    gateway_calls: defaultdict[str | None, deque[float]] = defaultdict(deque)

    async def _sweep(
        request: Request,
        change: ConnectionChange,
        connection_id: str,
        families: set[str] | None = None,
    ) -> dict[str, int]:
        """Restart or stop the sessions using the connection; the counts for the caller.

        :param families: Only sessions of these harness families; ``None`` covers all.
        """
        total = SweepResult()
        sessions = None
        if families is not None and len(families) > 1:  # one list for all of them
            sessions = await asyncio.to_thread(
                sessions_on_connection, connections.session_store, connection_id
            )
        for family in [None] if families is None else sorted(families):
            total += await apply_connection_change(
                change,
                conversation_store=connections.session_store,
                project_store=connections.project_store,
                host_registry=getattr(request.app.state, "host_registry", None),
                connection_id=connection_id,
                family=family,
                sessions=sessions,
            )
        return total.to_response()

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

        :param body: ``name`` and ``gateway_url`` are required; optional ``backend``,
            ``route``, ``models``, ``harnesses``, ``budget_key`` and ``shared`` (admins
            only). ``passthrough_families`` (personal Archestra connections) names the
            harnesses that keep the person's own login and send ``passthrough_key``;
            every other harness sends ``api_key``. Each key is required while a harness
            sends it.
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
        found = await asyncio.to_thread(owning_session, sessions, conversation)
        # A client can write the labels that make a row its parent's sub-agent, so the
        # caller must also be the runner of the session whose owner counts.
        if (
            found is None
            or found[0].runner_id != conversation.runner_id
            or user_id not in (None, found[1])
        ):
            raise OmnigentError(
                "Only the session's own runner can fetch its connection",
                code=ErrorCode.FORBIDDEN,
            )
        owner = found[1]
        payload = await resolve_managed_connection(
            owner,
            store=connections,
            connection_id=connection_id,
            session_id=session,
            # A sub-agent's host is its parent's.
            host_id=await asyncio.to_thread(routing_host_id, conversation, sessions),
        )
        if payload is None:
            return {"connected": False}
        # A refusal (the key the session's harness sends is not stored) carries its own
        # ``connected: false``.
        return {"connected": True, "owner": owner, **payload}

    @router.patch("/managed-connections/{connection_id}")
    async def update_connection(
        request: Request, response: Response, connection_id: str, body: dict[str, Any]
    ) -> dict[str, Any]:
        """Change fields or keys; a key left out is kept, ``null`` removes it.

        Idle sessions holding a changed key restart: a new ``passthrough_key`` restarts
        the passthrough harnesses' sessions, a new ``api_key`` the others.
        """
        response.headers["Cache-Control"] = "no-store"
        user_id = require_user(request, auth_provider)
        body = without_auth_mode(body)
        try:
            previous = await asyncio.to_thread(connections.secrets, connection_id, user_id=user_id)
        except ManagedConnectionError:
            previous = None  # the stored URL is no longer allowed; this edit can replace it
        before = previous.connection if previous else None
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
        changed = _changed_fields(previous, updated, body)
        if GATEWAY_FIELDS & changed:
            filled = await asyncio.to_thread(
                connections.fill_auto_models, connection_id, user_id=user_id
            )
            updated = filled or updated
        body_out = updated.to_response()
        # The reporting key is used for discovery, never delivered to runners.
        families = families_to_restart(before, updated, changed - {"budget_key"})
        if families is None or families:
            body_out["sessions"] = await _sweep(
                request, ConnectionChange.KEY_CHANGED, connection_id, families
            )
        return body_out

    @router.post("/managed-connections/{connection_id}/discover")
    async def discover_models(
        request: Request, response: Response, connection_id: str
    ) -> dict[str, Any]:
        """List what the connection's gateway serves, with the inference API key; sends
        no completion. Harnesses on the passthrough key are not listed.

        :returns: ``{"models", "warnings", "unlisted", "suggested_defaults"}``; each model
            has its vendor family, wire API, capabilities and the harnesses it suits.
        """
        response.headers["Cache-Control"] = "no-store"
        user_id = require_user(request, auth_provider)
        _count_gateway_call(gateway_calls[user_id])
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
            ``messages`` is the Anthropic call Claude Code makes. The call carries the
            inference API key; a harness on the passthrough key cannot be tested here.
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
        _count_gateway_call(gateway_calls[user_id])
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
