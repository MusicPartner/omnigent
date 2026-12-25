"""``/v1/projects`` connection binding: set, clear and config validation."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI

from omnigent.runtime.agent_cache import AgentCache
from omnigent.server.app import create_app
from omnigent.server.feature_flags import resolve_feature_flags
from omnigent.stores.agent_store.sqlalchemy_store import SqlAlchemyAgentStore
from omnigent.stores.artifact_store.local import LocalArtifactStore
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.file_store.sqlalchemy_store import SqlAlchemyFileStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore


def _app(db_uri: str, tmp_path: Path, features: str) -> FastAPI:
    artifact_store = LocalArtifactStore(str(tmp_path / "artifacts"))
    return create_app(
        agent_store=SqlAlchemyAgentStore(db_uri),
        file_store=SqlAlchemyFileStore(db_uri),
        conversation_store=SqlAlchemyConversationStore(db_uri),
        artifact_store=artifact_store,
        agent_cache=AgentCache(artifact_store=artifact_store, cache_dir=tmp_path / "cache"),
        project_store=SqlAlchemyProjectStore(db_uri),
        feature_flags=resolve_feature_flags({"OMNIGENT_FEATURES": features}),
        server_config={"project_required": True},
    )


@pytest_asyncio.fixture()
async def client(
    runtime_init: None, db_uri: str, tmp_path: Path
) -> AsyncIterator[httpx.AsyncClient]:
    app = _app(db_uri, tmp_path, "project_connections")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        yield c


@pytest_asyncio.fixture()
async def flag_off_client(
    runtime_init: None, db_uri: str, tmp_path: Path
) -> AsyncIterator[httpx.AsyncClient]:
    app = _app(db_uri, tmp_path, "")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        yield c


async def test_connection_routes_answer_404_while_the_feature_is_off(
    flag_off_client: httpx.AsyncClient,
) -> None:
    project_id = (await flag_off_client.post("/v1/projects", json={"name": "p"})).json()["id"]
    path = f"/v1/projects/{project_id}/connections/codex"

    # A malformed body still gets 404, not 422: the gate runs before parsing.
    assert (await flag_off_client.put(path, json={"codex_profile": "team-a"})).status_code == 404
    assert (await flag_off_client.put(path, content=b"not json")).status_code == 404
    assert (await flag_off_client.delete(path)).status_code == 404
    config = (await flag_off_client.get(f"/v1/projects/{project_id}")).json()["config"]
    assert config == {}


async def test_project_config_is_not_validated_for_connections_while_off(
    flag_off_client: httpx.AsyncClient,
) -> None:
    bad = {"connections": {"codex": {"codex_profile": "bad name"}}}
    resp = await flag_off_client.post("/v1/projects", json={"name": "p", "config": bad})
    assert resp.status_code == 200


async def test_a_stored_host_binding_opens_saves_back_and_clears(
    client: httpx.AsyncClient, db_uri: str
) -> None:
    """The settings page reads and sends back the whole config, this binding included."""
    connections = {"codex": {"source": "harness-native", "codex_profile": "team-a"}}
    config = {"workspace": "/w", "connections": connections}
    project_id = SqlAlchemyProjectStore(db_uri).create("d" * 32, "p", None, config).id
    path = f"/v1/projects/{project_id}"

    assert (await client.get(path)).json()["config"] == config
    renamed = await client.patch(path, json={"name": "q", "config": {**config, "icon": "x"}})
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["config"] == {**config, "icon": "x"}
    kept = await client.patch(path, json={"config": {"workspace": "/w"}})
    assert kept.json()["config"] == config

    put = f"{path}/connections/codex"
    same = await client.put(put, json=connections["codex"])
    assert same.status_code == 200, same.text
    assert same.json()["config"] == config

    edited = {**connections["codex"], "enforce": False}
    for refused in (
        await client.patch(path, json={"config": {"connections": {"codex": edited}}}),
        await client.put(put, json=edited),
    ):
        assert refused.status_code == 400
    assert (await client.get(path)).json()["config"] == config

    cleared = await client.delete(f"{path}/connections/codex")
    assert cleared.status_code == 200
    assert cleared.json()["config"] == {"workspace": "/w"}


@pytest.mark.parametrize(
    ("family", "binding", "names"),
    [
        ("codex", {"codex_profile": "team-a"}, "a Codex profile"),
        (
            "claude",
            {"source": "harness-native", "claude_settings": "/s.json"},
            "a Claude settings",
        ),
    ],
)
async def test_a_new_host_binding_is_refused_on_every_write(
    client: httpx.AsyncClient, family: str, binding: dict[str, str], names: str
) -> None:
    config = {"connections": {family: binding}}
    project_id = (await client.post("/v1/projects", json={"name": "p"})).json()["id"]
    path = f"/v1/projects/{project_id}"
    for response in (
        await client.post("/v1/projects", json={"name": "other", "config": config}),
        await client.patch(path, json={"config": config}),
        await client.put(f"{path}/connections/{family}", json=binding),
    ):
        assert response.status_code == 400
        assert names in response.text
        assert f"Bind a managed {family} connection instead" in response.text
    assert (await client.get(path)).json()["config"] == {}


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
