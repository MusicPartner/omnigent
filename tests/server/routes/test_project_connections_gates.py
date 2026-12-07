"""The ``project_connections`` feature gates session creation and project rebinding."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from omnigent.db.utils import builtin_agent_id
from omnigent.runtime.agent_cache import AgentCache
from omnigent.server.app import create_app
from omnigent.server.feature_flags import resolve_feature_flags
from omnigent.stores.agent_store.sqlalchemy_store import SqlAlchemyAgentStore
from omnigent.stores.artifact_store.local import LocalArtifactStore
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.file_store.sqlalchemy_store import SqlAlchemyFileStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore

pytestmark = pytest.mark.asyncio

AGENT_NAME = "generic-builtin"
AGENT_ID = builtin_agent_id(AGENT_NAME)
ROUTING_LABEL = "omnigent.project_connection"
NOTE_LABEL = "omnigent.project_connection_note"
CODEX_PROJECT = {"connections": {"codex": {"codex_profile": "team-a"}}}


@pytest.fixture()
def make_client(
    runtime_init: None, db_uri: str, tmp_path: Path
) -> Callable[[str, bool], httpx.AsyncClient]:
    def build(features: str, project_required: bool) -> httpx.AsyncClient:
        artifact_store = LocalArtifactStore(str(tmp_path / "artifacts"))
        agent_store = SqlAlchemyAgentStore(db_uri)
        agent_store.create(AGENT_ID, AGENT_NAME, f"{AGENT_ID}/bundle")
        app: FastAPI = create_app(
            agent_store=agent_store,
            file_store=SqlAlchemyFileStore(db_uri),
            conversation_store=SqlAlchemyConversationStore(db_uri),
            artifact_store=artifact_store,
            agent_cache=AgentCache(artifact_store=artifact_store, cache_dir=tmp_path / "cache"),
            project_store=SqlAlchemyProjectStore(db_uri),
            feature_flags=resolve_feature_flags({"OMNIGENT_FEATURES": features}),
            server_config={"project_required": project_required},
        )
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")

    return build


@pytest.mark.parametrize(
    ("features", "required", "status"),
    [
        ("project_connections", True, 400),
        ("project_connections", False, 201),
        # The config key does nothing while the feature is off.
        ("", True, 201),
    ],
)
async def test_project_required_applies_only_while_connections_are_on(
    make_client: Callable[[str, bool], httpx.AsyncClient],
    features: str,
    required: bool,
    status: int,
) -> None:
    async with make_client(features, required) as client:
        response = await client.post("/v1/sessions", json={"agent_id": AGENT_ID})
    assert response.status_code == status, response.text
    if status == 400:
        assert "requires a project" in response.text


@pytest.mark.parametrize(("features", "noted"), [("project_connections", True), ("", False)])
async def test_project_change_rebinds_a_routed_session_only_while_on(
    make_client: Callable[[str, bool], httpx.AsyncClient], features: str, noted: bool
) -> None:
    async with make_client(features, False) as client:
        project = await client.post("/v1/projects", json={"name": "p", "config": CODEX_PROJECT})
        project_id = project.json()["id"]
        created = await client.post(
            "/v1/sessions",
            json={"agent_id": AGENT_ID, "labels": {ROUTING_LABEL: "codex+isolated"}},
        )
        assert created.status_code == 201, created.text
        session_id = created.json()["id"]

        moved = await client.patch(f"/v1/sessions/{session_id}", json={"project_id": project_id})
        assert moved.status_code == 200, moved.text
        labels = (await client.get(f"/v1/sessions/{session_id}")).json()["labels"]

    assert (NOTE_LABEL in labels) is noted
