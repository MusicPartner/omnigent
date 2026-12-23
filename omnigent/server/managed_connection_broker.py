"""Credential-broker resolver for server-managed connections.

Plugged into :mod:`omnigent.server.routes.host_credentials` under the provider
name ``managed_connections``. It vends a connection's key to the host of the
session owner, and only when the connection is visible to that owner (their own
or a shared one) and the *requesting session's own project* binds it. A host
cannot ask for an arbitrary connection by id, and a session without a project, or
in another project, gets nothing.
"""

from __future__ import annotations

import asyncio
import functools
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import Request

from omnigent.gateway_models import AUTH_SUBSCRIPTION, AUTH_VIRTUAL_KEY
from omnigent.managed_connections import STORE_PROVIDER, ManagedConnections, attribution_headers
from omnigent.project_connections import connections_enabled, session_project_id

#: Legacy timeout retained for callers that tune discovery. Delivery reads only stored data.
_DISCOVERY_WAIT_S = 8.0


async def resolve_managed_connection(
    user_id: str,
    *,
    store: ManagedConnections,
    client: object | None = None,  # noqa: ARG001 - broker resolver signature
    connection_id: str | None = None,
    session_id: str | None = None,
    host_id: str | None = None,
) -> dict[str, Any] | None:
    """The connection's base URL, models and key for *user_id*, or ``None``.

    The key follows the session's harness family: a passthrough family gets the
    connection's passthrough key with the ``subscription_passthrough`` auth mode (the
    harness keeps the person's own login); any other family gets the inference API
    key. When the family's key is not stored the reply is ``{"connected": False,
    "problem": "passthrough_key_missing" | "connection_key_missing", ...}`` and the
    runner refuses the session: one key never stands in for the other. Both replies say
    whether the project enforces the connection.

    :param user_id: The session owner the launch token resolved to.
    :param store: The connection service.
    :param connection_id: The connection the session's project binds.
    :param session_id: The session asking; its project must bind the connection.
    :param host_id: The host the launch token authenticated; the session must run there.
    """
    if not connection_id or not session_id or not host_id:
        return None

    binding = await asyncio.to_thread(
        store.session_binding,
        connection_id,
        session_id=session_id,
        host_id=host_id,
        user_id=user_id,
    )
    if binding is None:
        return None

    def read() -> dict[str, Any] | None:
        secrets = store.secrets(connection_id, user_id=user_id)
        if secrets is None:
            return None
        connection = secrets.connection
        family = store.session_family(session_id)
        found = secrets.family_key(family)
        if found.key is None:
            return {
                "connected": False,
                "problem": found.problem,
                "family": family,
                "enforced": binding.enforce,
            }
        payload: dict[str, Any] = {
            "connection": connection.id,
            "base_url": connection.base_url,
            "anthropic_base_url": connection.anthropic_base_url,
            "openai_base_url": connection.openai_base_url,
            "copilot_base_url": connection.copilot_base_url,
            "models": []
            if family in connection.native_catalog_families
            else connection.delivered_models(),
            "harnesses": list(connection.harnesses),
            "api_key": found.key,
            # Passthrough: the key only names the person; the harness keeps its own login.
            "auth_mode": AUTH_SUBSCRIPTION if found.passthrough else AUTH_VIRTUAL_KEY,
            "enforced": binding.enforce,
        }
        if store.attribution_headers_enabled and store.session_store is not None:
            conversation = store.session_store.get_conversation(session_id)
            payload["headers"] = attribution_headers(
                connection.backend,
                project_id=session_project_id(store.session_store, conversation)
                if conversation
                else None,
                session_id=session_id,
            )
        return payload

    return await asyncio.to_thread(read)


def broker_only_resolver(
    request: Request, connection_id: str | None, session_id: str | None
) -> Callable[..., Awaitable[dict[str, Any] | None]] | None:
    """The resolver of a provider only the credential broker serves, or ``None`` (a 404).

    Managed connections are not in ``connection_providers()``: the app builder wires those
    from an OAuth config and would replace the connections' store with ``None``.

    :param request: The authenticated broker request; its path names the provider and the
        host the launch token belongs to.
    :param connection_id: The connection the host asks for.
    :param session_id: The session it asks for.
    :returns: The resolver bound to this host's request; ``None`` for another provider, or
        while the ``project_connections`` feature is off.
    """
    if request.path_params["provider"] != STORE_PROVIDER or not connections_enabled(request):
        return None
    return functools.partial(
        resolve_managed_connection,
        connection_id=connection_id,
        session_id=session_id,
        host_id=request.path_params["host_id"],
    )
