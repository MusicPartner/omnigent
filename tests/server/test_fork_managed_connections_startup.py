"""A server with a credential cipher starts with its connections or not at all."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import FastAPI
from sqlalchemy.exc import OperationalError

from omnigent.planes.routes import iter_effective_routes
from omnigent.runtime.agent_cache import AgentCache
from omnigent.server.app import create_app
from omnigent.server.feature_flags import resolve_feature_flags
from omnigent.stores.agent_store.sqlalchemy_store import SqlAlchemyAgentStore
from omnigent.stores.artifact_store.local import LocalArtifactStore
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.credential_store.local_cipher import (
    CREDENTIAL_LOCAL_KEY_ENV_VAR,
    CREDENTIAL_LOCAL_KEY_FILE_ENV_VAR,
    generate_local_key,
)
from omnigent.stores.credential_store.secret_cipher import (
    CREDENTIAL_CIPHER_ENV_VAR,
    CREDENTIAL_KMS_KEY_ENV_VAR,
)
from omnigent.stores.credential_store.vault_cipher import CREDENTIAL_VAULT_KEY_ENV_VAR
from omnigent.stores.file_store.sqlalchemy_store import SqlAlchemyFileStore

_CIPHER_ENV = (
    CREDENTIAL_CIPHER_ENV_VAR,
    CREDENTIAL_KMS_KEY_ENV_VAR,
    CREDENTIAL_LOCAL_KEY_ENV_VAR,
    CREDENTIAL_LOCAL_KEY_FILE_ENV_VAR,
    CREDENTIAL_VAULT_KEY_ENV_VAR,
)


@pytest.fixture(autouse=True)
def _no_cipher(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in _CIPHER_ENV:
        monkeypatch.delenv(name, raising=False)


def _start(db_uri: str, tmp_path: Path, connections_uri: str | None = None) -> FastAPI:
    artifact_store = LocalArtifactStore(str(tmp_path / "artifacts"))
    conversations = SqlAlchemyConversationStore(db_uri)
    if connections_uri is not None:
        conversations.storage_location = connections_uri
    return create_app(
        agent_store=SqlAlchemyAgentStore(db_uri),
        file_store=SqlAlchemyFileStore(db_uri),
        conversation_store=conversations,
        artifact_store=artifact_store,
        agent_cache=AgentCache(artifact_store=artifact_store, cache_dir=tmp_path / "cache"),
        feature_flags=resolve_feature_flags({"OMNIGENT_FEATURES": "project_connections"}),
    )


def _has_routes(app: FastAPI) -> bool:
    return any(
        getattr(route, "path", "").startswith("/v1/managed-connections")
        for route in iter_effective_routes(app.routes)
    )


def test_without_a_cipher_there_is_no_store_and_no_route(
    runtime_init: None, db_uri: str, tmp_path: Path
) -> None:
    app = _start(db_uri, tmp_path)
    assert app.state.managed_connections_store is None
    assert not _has_routes(app)


def test_a_configured_key_brings_the_store_and_its_routes(
    runtime_init: None, db_uri: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(CREDENTIAL_LOCAL_KEY_ENV_VAR, generate_local_key())
    app = _start(db_uri, tmp_path)
    assert app.state.managed_connections_store is not None
    assert _has_routes(app)


def test_a_configured_key_with_an_unusable_database_stops_the_start(
    runtime_init: None, db_uri: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(CREDENTIAL_LOCAL_KEY_ENV_VAR, generate_local_key())
    # A directory is no database file.
    with pytest.raises(OperationalError):
        _start(db_uri, tmp_path, f"sqlite:///{tmp_path.as_posix()}")


def test_a_selected_cipher_without_its_key_stops_the_start(
    runtime_init: None, db_uri: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(CREDENTIAL_CIPHER_ENV_VAR, "local")
    with pytest.raises(ValueError, match="its key is unset"):
        _start(db_uri, tmp_path)
