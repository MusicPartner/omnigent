"""``/v1/projects`` connection binding: set, clear and config validation."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest_asyncio
from fastapi import FastAPI

from omnigent.runtime.agent_cache import AgentCache
from omnigent.server.app import create_app
from omnigent.stores.agent_store.sqlalchemy_store import SqlAlchemyAgentStore
from omnigent.stores.artifact_store.local import LocalArtifactStore
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.file_store.sqlalchemy_store import SqlAlchemyFileStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore


@pytest_asyncio.fixture()
async def client(
    runtime_init: None, db_uri: str, tmp_path: Path
) -> AsyncIterator[httpx.AsyncClient]:
    artifact_store = LocalArtifactStore(str(tmp_path / "artifacts"))
    app: FastAPI = create_app(
        agent_store=SqlAlchemyAgentStore(db_uri),
        file_store=SqlAlchemyFileStore(db_uri),
        conversation_store=SqlAlchemyConversationStore(db_uri),
        artifact_store=artifact_store,
        agent_cache=AgentCache(artifact_store=artifact_store, cache_dir=tmp_path / "cache"),
        project_store=SqlAlchemyProjectStore(db_uri),
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        yield c


async def test_set_and_clear_a_connection_keeps_other_config(client: httpx.AsyncClient) -> None:
    created = await client.post("/v1/projects", json={"name": "p", "config": {"workspace": "/w"}})
    project_id = created.json()["id"]

    resp = await client.put(
        f"/v1/projects/{project_id}/connections/codex", json={"codex_profile": "team-a"}
    )
    assert resp.status_code == 200
    assert resp.json()["config"] == {
        "workspace": "/w",
        "connections": {
            "codex": {
                "source": "harness-native",
                "enforce": True,
                "isolate_config": True,
                "codex_profile": "team-a",
            }
        },
    }
    fetched = await client.get(f"/v1/projects/{project_id}")
    assert fetched.json()["config"]["connections"]["codex"]["codex_profile"] == "team-a"

    resp = await client.delete(f"/v1/projects/{project_id}/connections/codex")
    assert resp.status_code == 200
    assert resp.json()["config"] == {"workspace": "/w"}


async def test_connection_with_a_key_or_unknown_family_is_refused(
    client: httpx.AsyncClient,
) -> None:
    project_id = (await client.post("/v1/projects", json={"name": "p"})).json()["id"]

    resp = await client.put(
        f"/v1/projects/{project_id}/connections/codex",
        json={"codex_profile": "team-a", "api_key": "sk-secret"},
    )
    assert resp.status_code == 400
    assert "never keys" in resp.text
    assert "sk-secret" not in resp.text
    resp = await client.put(f"/v1/projects/{project_id}/connections/gemini", json={})
    assert resp.status_code == 400
    assert (await client.get(f"/v1/projects/{project_id}")).json()["config"] == {}


async def test_unknown_project_is_not_found(client: httpx.AsyncClient) -> None:
    resp = await client.put("/v1/projects/nope/connections/codex", json={"codex_profile": "a"})
    assert resp.status_code == 404
    assert (await client.delete("/v1/projects/nope/connections/codex")).status_code == 404


async def test_create_and_patch_validate_a_connections_block(client: httpx.AsyncClient) -> None:
    bad = {"connections": {"codex": {"codex_profile": "bad name"}}}
    resp = await client.post("/v1/projects", json={"name": "p", "config": bad})
    assert resp.status_code == 400

    project_id = (await client.post("/v1/projects", json={"name": "p"})).json()["id"]
    resp = await client.patch(f"/v1/projects/{project_id}", json={"config": bad})
    assert resp.status_code == 400
    good = {"connections": {"claude": {"claude_settings": "/s.json"}}}
    resp = await client.patch(f"/v1/projects/{project_id}", json={"config": good})
    assert resp.status_code == 200
