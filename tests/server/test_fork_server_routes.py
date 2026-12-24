"""The fork's routes, mounted ahead of upstream's, never shadow an upstream route."""

from __future__ import annotations

from collections import Counter
from pathlib import Path

from fastapi.routing import APIRoute, APIWebSocketRoute

from omnigent.managed_connections import ManagedConnections
from omnigent.planes.routes import iter_effective_routes, original_route
from omnigent.runtime.agent_cache import AgentCache
from omnigent.server.app import create_app
from omnigent.server.feature_flags import Feature, resolve_feature_flags
from omnigent.stores.agent_store.sqlalchemy_store import SqlAlchemyAgentStore
from omnigent.stores.artifact_store.local import LocalArtifactStore
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.credential_store.local_cipher import LocalSecretCipher
from omnigent.stores.credential_store.sqlalchemy_store import CredentialStore
from omnigent.stores.file_store.sqlalchemy_store import SqlAlchemyFileStore
from omnigent.stores.host_store import HostStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore


def test_no_two_routes_share_a_method_and_path_with_every_feature_on(
    runtime_init: None, db_uri: str, tmp_path: Path
) -> None:
    artifact_store = LocalArtifactStore(str(tmp_path / "artifacts"))
    app = create_app(
        agent_store=SqlAlchemyAgentStore(db_uri),
        file_store=SqlAlchemyFileStore(db_uri),
        conversation_store=SqlAlchemyConversationStore(db_uri),
        artifact_store=artifact_store,
        agent_cache=AgentCache(artifact_store=artifact_store, cache_dir=tmp_path / "cache"),
        project_store=SqlAlchemyProjectStore(db_uri),
        host_store=HostStore(db_uri),
        managed_connections=ManagedConnections(
            CredentialStore(db_uri, LocalSecretCipher(b"k" * 32))
        ),
        feature_flags=resolve_feature_flags(
            {"OMNIGENT_FEATURES": ",".join(feature.value for feature in Feature)}
        ),
    )

    routes = Counter[tuple[str, str]]()
    for route in iter_effective_routes(app.routes):
        if isinstance(original_route(route), APIRoute):
            routes.update((method, route.path) for method in route.methods)
        elif isinstance(original_route(route), APIWebSocketRoute):
            routes[("WEBSOCKET", route.path)] += 1

    assert routes[("GET", "/v1/managed-connections")] == 1
    duplicates = sorted(key for key, count in routes.items() if count > 1)
    assert not duplicates, f"the first-mounted route silently wins: {duplicates}"
