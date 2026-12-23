"""Connection keys with two servers on one database."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import httpx
import pytest

from omnigent.entities import ProviderConnection
from omnigent.gateway_discovery import gateway_policy_from_config
from omnigent.managed_connection_store import ManagedConnectionStore
from omnigent.managed_connections import ManagedConnection, ManagedConnections
from omnigent.stores.credential_store.local_cipher import LocalSecretCipher
from omnigent.stores.credential_store.sqlalchemy_store import CredentialStore

OLD_KEY = "sk-inference-old-1234567890"
NEW_KEY = "sk-inference-new-0987654321"
ORIGIN = "https://gateway.example.com"


class _InterruptedStore(CredentialStore):
    """A server's store; ``after_read`` runs once, when the next read has returned its row."""

    after_read: Callable[[], object] | None = None

    def get(self, *args: Any, **kwargs: Any) -> ProviderConnection | None:
        row = super().get(*args, **kwargs)
        if (interrupt := self.after_read) is not None:
            self.after_read = None
            interrupt()
        return row


@pytest.fixture
def store(db_uri: str) -> _InterruptedStore:
    """The store of the server that refreshes the catalog."""
    return _InterruptedStore(db_uri, LocalSecretCipher(b"k" * 32))


@pytest.fixture
def other_server(db_uri: str) -> ManagedConnections:
    return ManagedConnections(CredentialStore(db_uri, LocalSecretCipher(b"k" * 32)))


@pytest.fixture
def connection_id(other_server: ManagedConnections) -> str:
    body = {"name": "Team", "gateway_url": ORIGIN, "api_key": OLD_KEY}
    return other_server.create(body, user_id="alice", allow_shared=False).id


def _refresh(
    store: _InterruptedStore, connection_id: str, meanwhile: Callable[[], object]
) -> ManagedConnection | None:
    """Refresh the catalog; *meanwhile* runs right after the refresh has read the row to save."""

    def gateway(request: httpx.Request) -> httpx.Response:
        store.after_read = meanwhile
        return httpx.Response(200, json={"data": [{"id": "gpt-6-luna"}]})

    service = ManagedConnections(store)
    service.gateway_policy = gateway_policy_from_config(
        {"managed_connections": {"allowed_gateway_origins": [ORIGIN]}}
    )
    service.gateway_transport = httpx.MockTransport(gateway)
    refreshed = service.fill_auto_models(connection_id, user_id="alice")
    assert store.after_read is None, "the refresh read nothing after the gateway answered"
    return refreshed


def _stored_key(service: ManagedConnections, connection_id: str) -> str | None:
    """Which key is stored, by name: a failing comparison must not print a key."""
    secrets = service.secrets(connection_id, user_id="alice")
    return {OLD_KEY: "old", NEW_KEY: "new"}.get(secrets.api_key) if secrets else None


def test_only_a_read_returns_the_keys_and_no_row_prints_them(store: _InterruptedStore) -> None:
    rows = ManagedConnectionStore(store)
    saved = rows.save("alice", "c1", keys={"api_key": OLD_KEY}, metadata={"name": "Team"})
    rows.save("bob", "c2", keys={"api_key": OLD_KEY}, metadata={"name": "Other"})

    found = rows.read("alice", "c1")
    listed = rows.owned_by({"alice"})

    assert found is not None and found.secret is not None
    assert [*found.secret] == ["api_key"]
    assert [(row.account_id, row.secret) for row in listed] == [("c1", None)]
    assert rows.metadata("alice", "c1") == {"name": "Team"}
    assert not any(OLD_KEY in repr(row) for row in (saved, found, *listed))
    assert rows.delete("alice", "c1") and not rows.delete("alice", "c1")
    assert rows.read("alice", "c1") is None and rows.metadata("alice", "c1") == {}


def test_a_catalog_refresh_does_not_restore_a_key_rotated_on_another_server(
    store: _InterruptedStore, other_server: ManagedConnections, connection_id: str
) -> None:
    def rotate() -> None:
        other_server.update(connection_id, {"api_key": NEW_KEY}, user_id="alice", is_admin=False)

    _refresh(store, connection_id, rotate)

    assert _stored_key(other_server, connection_id) == "new"
