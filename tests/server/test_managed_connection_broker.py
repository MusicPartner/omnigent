"""The credential broker vends a managed connection's key only to its bound owner."""

from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

from omnigent.managed_connections import ManagedConnections
from omnigent.server.managed_connection_broker import resolve_managed_connection
from omnigent.server.routes.host_credentials import create_host_credentials_router
from omnigent.stores.credential_store.local_cipher import LocalSecretCipher
from omnigent.stores.credential_store.sqlalchemy_store import CredentialStore

KEY = "sk-live-1234567890abcdef"
BODY = {
    "name": "Team A",
    "gateway_url": "https://gateway.example.com",
    "route": "/v1/router",
    "api_key": KEY,
    "models": [{"id": "main", "default": True}],
}


class _Projects:
    def __init__(self) -> None:
        self.bound: dict[str, str] = {}

    def list(self, *, user_id: str | None):
        connection_id = self.bound.get(user_id or "")
        config = (
            {"connections": {"claude": {"source": "managed", "connection_id": connection_id}}}
            if connection_id
            else {}
        )
        return [SimpleNamespace(config=config)]


@pytest.fixture
def service(db_uri: str) -> ManagedConnections:
    managed = ManagedConnections(CredentialStore(db_uri, LocalSecretCipher(b"k" * 32)))
    managed.project_store = _Projects()
    return managed


async def test_vends_to_the_bound_owner(service: ManagedConnections) -> None:
    created = service.create(BODY, user_id="alice", allow_shared=False)
    service.project_store.bound["alice"] = created.id
    payload = await resolve_managed_connection("alice", store=service, connection_id=created.id)
    assert payload is not None
    assert payload["api_key"] == KEY
    assert payload["base_url"] == "https://gateway.example.com/v1/router"
    assert payload["models"] == [{"id": "main", "default": True}]


async def test_refuses_unbound_foreign_missing_and_empty_ids(service: ManagedConnections) -> None:
    created = service.create(BODY, user_id="alice", allow_shared=False)
    # Visible to alice but no project of hers binds it.
    assert (
        await resolve_managed_connection("alice", store=service, connection_id=created.id) is None
    )
    # Bound by bob's project, yet not visible to bob.
    service.project_store.bound["bob"] = created.id
    assert await resolve_managed_connection("bob", store=service, connection_id=created.id) is None
    assert await resolve_managed_connection("alice", store=service, connection_id="0" * 32) is None
    assert await resolve_managed_connection("alice", store=service, connection_id=None) is None


async def test_a_shared_connection_is_vended_to_any_binding_user(
    service: ManagedConnections,
) -> None:
    shared = service.create({**BODY, "shared": True}, user_id="root", allow_shared=True)
    service.project_store.bound["bob"] = shared.id
    payload = await resolve_managed_connection("bob", store=service, connection_id=shared.id)
    assert payload is not None and payload["api_key"] == KEY


async def test_route_authenticates_by_launch_token_and_never_caches(
    service: ManagedConnections,
) -> None:
    created = service.create(BODY, user_id="alice", allow_shared=False)
    service.project_store.bound["alice"] = created.id

    class _Hosts:
        def resolve_launch_token(self, host_id: str, token: str):
            return SimpleNamespace(user_id="alice") if token == "good" else None

    app = FastAPI()
    app.state.managed_connections_store = service
    app.include_router(create_host_credentials_router(_Hosts()), prefix="/v1")
    path = "/v1/hosts/h1/credentials/managed_connections"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        denied = await c.get(
            path, params={"connection": created.id}, headers={"x-omnigent-host-token": "bad"}
        )
        assert denied.status_code == 401 and KEY not in denied.text
        ok = await c.get(
            path, params={"connection": created.id}, headers={"x-omnigent-host-token": "good"}
        )
        assert ok.status_code == 200
        assert ok.headers["cache-control"] == "no-store"
        assert ok.json()["api_key"] == KEY and ok.json()["owner"] == "alice"
        missing = await c.get(path, headers={"x-omnigent-host-token": "good"})
        assert missing.json() == {"connected": False}
