"""DELETE /v1/projects/{id} keeps the project's sessions, unfiled and listed."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
import pytest_asyncio

from omnigent.server.connection_session_sweep import ConnectionChange
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.server.routes.test_project_connections_api import _app


@pytest_asyncio.fixture()
async def client(
    runtime_init: None, db_uri: str, tmp_path: Path
) -> AsyncIterator[httpx.AsyncClient]:
    app = _app(db_uri, tmp_path, "project_connections")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        yield c


async def test_delete_project_lists_its_session_as_unfiled(
    client: httpx.AsyncClient, db_uri: str
) -> None:
    store = SqlAlchemyConversationStore(db_uri)
    project_id = (await client.post("/v1/projects", json={"name": "p"})).json()["id"]
    session = store.create_conversation()
    store.set_conversation_project(session.id, project_id)

    deleted = await client.delete(f"/v1/projects/{project_id}")

    assert deleted.status_code == 200
    assert store.get_conversation(session.id).project_id is None
    assert session.id in {c.id for c in store.list_conversations(project="").data}


async def test_delete_project_unbinds_its_managed_connection_from_sessions(
    client: httpx.AsyncClient, db_uri: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    connection_id = "c" * 32
    calls: list[dict[str, object]] = []

    async def record(change: object, **kwargs: object) -> None:
        calls.append({"change": change, **kwargs})

    monkeypatch.setattr("omnigent._fork.project_connection_routes.apply_connection_change", record)
    project_id = "d" * 32
    # Stored directly: the create route only accepts connections that exist.
    SqlAlchemyProjectStore(db_uri).create(
        project_id,
        "p",
        None,
        {"connections": {"codex": {"source": "managed", "connection_id": connection_id}}},
    )

    assert (await client.delete(f"/v1/projects/{project_id}")).status_code == 200

    assert [(c["change"], c["connection_id"], c["project_id"]) for c in calls] == [
        (ConnectionChange.PROJECT_DELETED, connection_id, project_id)
    ]


async def test_delete_of_a_missing_project_is_404(client: httpx.AsyncClient) -> None:
    project_id = (await client.post("/v1/projects", json={"name": "p"})).json()["id"]

    assert (await client.delete(f"/v1/projects/{project_id}")).status_code == 200
    assert (await client.delete(f"/v1/projects/{project_id}")).status_code == 404
