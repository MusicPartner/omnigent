"""Connection keys with two servers on one database."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import httpx
import pytest
from sqlalchemy import update

from omnigent.db.account_authority import account_authority_scope
from omnigent.db.db_models import SqlConnection
from omnigent.entities import ProviderConnection
from omnigent.errors import ErrorCode, OmnigentError
from omnigent.gateway_discovery import gateway_policy_from_config
from omnigent.managed_connection_store import ManagedConnectionStore
from omnigent.managed_connections import (
    ManagedConnection,
    ManagedConnectionError,
    ManagedConnections,
)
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
        listed = [{"id": "gpt-6-luna"}, {"id": "claude-haiku-5"}]
        return httpx.Response(200, json={"data": listed})

    service = ManagedConnections(store)
    service.gateway_policy = gateway_policy_from_config(
        {"managed_connections": {"allowed_gateway_origins": [ORIGIN]}}
    )
    service.gateway_transport = httpx.MockTransport(gateway)
    refreshed = service.fill_auto_models(connection_id, user_id="alice")
    assert store.after_read is None, "the refresh read nothing after the gateway answered"
    return refreshed


def _stored_key(
    service: ManagedConnections, connection_id: str, field: str = "api_key"
) -> str | None:
    """Which key is stored, by name: a failing comparison must not print a key."""
    secrets = service.secrets(connection_id, user_id="alice")
    return {OLD_KEY: "old", NEW_KEY: "new"}.get(getattr(secrets, field)) if secrets else None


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


#: What the other server saves during a refresh; ``None`` deletes the connection.
_CHANGES: dict[str, dict[str, str] | None] = {
    "new key": {"api_key": NEW_KEY},
    "new gateway": {"gateway_url": "https://other.example.com", "api_key": NEW_KEY},
    "new name": {"name": "Renamed"},
    "deleted": None,
}


@pytest.mark.parametrize(
    ("change", "key"),
    [("new key", "new"), ("new gateway", "new"), ("new name", "old"), ("deleted", None)],
)
def test_a_change_saved_on_another_server_during_a_catalog_refresh_stands(
    store: _InterruptedStore,
    other_server: ManagedConnections,
    connection_id: str,
    change: str,
    key: str | None,
) -> None:
    saved: list[ManagedConnection | None] = []

    def save() -> None:
        body = _CHANGES[change]
        if body is None:
            other_server.delete(connection_id, user_id="alice", is_admin=False)
            saved.append(None)
        else:
            saved.append(other_server.update(connection_id, body, user_id="alice", is_admin=False))

    refreshed = _refresh(store, connection_id, save)

    assert _stored_key(other_server, connection_id) == key
    assert [refreshed] == saved == [other_server.get(connection_id, user_id="alice")]


@pytest.mark.parametrize(("damaged", "status"), [(False, "ok"), (True, "failed")])
def test_a_catalog_refresh_writes_no_key(
    store: _InterruptedStore, connection_id: str, damaged: bool, status: str
) -> None:
    """A key that cannot be decrypted is kept too: the right cipher key may come back."""
    rows = ManagedConnectionStore(store)
    if damaged:
        with store._session_immediate("damage") as session:
            session.execute(update(SqlConnection).values(secret_enc="damaged"))
    before = rows.version("alice", connection_id)

    refreshed = _refresh(store, connection_id, lambda: None)

    after = rows.version("alice", connection_id)
    assert refreshed is not None and refreshed.auto_models is not None
    assert refreshed.auto_models["status"] == status
    assert before is not None and after is not None
    assert after[0] == before[0] and after[1] != before[1]


def test_a_catalog_refresh_for_a_removed_account_is_refused(
    store: _InterruptedStore, connection_id: str
) -> None:
    before = ManagedConnectionStore(store).version("alice", connection_id)
    with (
        account_authority_scope("alice", "removed-generation"),
        pytest.raises(OmnigentError, match="revoked"),
    ):
        _refresh(store, connection_id, lambda: None)
    assert ManagedConnectionStore(store).version("alice", connection_id) == before


@pytest.fixture
def two_key_connection(other_server: ManagedConnections) -> str:
    """Claude sends the passthrough key, Codex the inference API key."""
    body = {
        "name": "Team",
        "gateway_url": ORIGIN,
        "backend": "archestra",
        "harnesses": ["claude", "codex"],
        "passthrough_families": ["claude"],
        "passthrough_key": OLD_KEY,
        "api_key": OLD_KEY,
    }
    return other_server.create(body, user_id="alice", allow_shared=False).id


@pytest.mark.parametrize(
    ("edit", "passthrough_key"),
    [({"name": "Renamed"}, "old"), ({"passthrough_key": NEW_KEY}, "new")],
    ids=["rename", "another-harness-key"],
)
def test_an_edit_keeps_a_key_replaced_on_another_server_meanwhile(
    store: _InterruptedStore,
    other_server: ManagedConnections,
    two_key_connection: str,
    edit: dict[str, str],
    passthrough_key: str,
) -> None:
    store.after_read = lambda: other_server.update(
        two_key_connection, {"api_key": NEW_KEY}, user_id="alice", is_admin=False
    )

    updated = ManagedConnections(store).update(
        two_key_connection, edit, user_id="alice", is_admin=False
    )

    assert _stored_key(other_server, two_key_connection) == "new"
    assert _stored_key(other_server, two_key_connection, "passthrough_key") == passthrough_key
    assert updated == other_server.get(two_key_connection, user_id="alice")


def test_an_edit_does_not_bring_back_a_connection_deleted_meanwhile(
    store: _InterruptedStore, other_server: ManagedConnections, connection_id: str
) -> None:
    store.after_read = lambda: other_server.delete(connection_id, user_id="alice", is_admin=False)
    edit = {"name": "Renamed"}
    assert (
        ManagedConnections(store).update(connection_id, edit, user_id="alice", is_admin=False)
        is None
    )
    assert other_server.get(connection_id, user_id="alice") is None


def test_an_edit_overtaken_twice_is_refused_as_a_conflict(
    store: _InterruptedStore, other_server: ManagedConnections, connection_id: str
) -> None:
    names = iter(["First", "Second", "Third"])

    def overtake() -> None:
        other_server.update(connection_id, {"name": next(names)}, user_id="alice", is_admin=False)
        store.after_read = overtake

    store.after_read = overtake
    with pytest.raises(ManagedConnectionError, match="changed at the same time") as refused:
        ManagedConnections(store).update(
            connection_id, {"api_key": NEW_KEY}, user_id="alice", is_admin=False
        )

    assert refused.value.code == ErrorCode.CONFLICT
    stored = other_server.get(connection_id, user_id="alice")
    assert stored is not None and stored.name == "Second"
    assert _stored_key(other_server, connection_id) == "old"


def test_a_rename_does_not_write_the_keys(
    store: _InterruptedStore, other_server: ManagedConnections, connection_id: str
) -> None:
    rows = ManagedConnectionStore(store)
    before = rows.version("alice", connection_id)
    other_server.update(connection_id, {"name": "Renamed"}, user_id="alice", is_admin=False)
    after = rows.version("alice", connection_id)
    assert before is not None and after is not None
    assert after[0] == before[0] and after[1] != before[1]
