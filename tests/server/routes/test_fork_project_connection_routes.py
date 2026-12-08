"""The fork patch mounts the project connection routes on the projects router."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest_asyncio

from omnigent.server.routes.projects import create_projects_router
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.server.routes.test_project_connections_api import _app

_PATH = "/projects/{project_id}/connections/{family}"


def test_projects_router_contains_the_connection_routes(db_uri: str, runtime_init: None) -> None:
    router = create_projects_router(SqlAlchemyProjectStore(db_uri))

    methods = {m for r in router.routes if getattr(r, "path", "") == _PATH for m in r.methods}
    assert methods == {"PUT", "DELETE"}


@pytest_asyncio.fixture()
async def on_client(
    runtime_init: None, db_uri: str, tmp_path: Path
) -> AsyncIterator[httpx.AsyncClient]:
    app = _app(db_uri, tmp_path, "project_connections")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        yield c


@pytest_asyncio.fixture()
async def off_client(
    runtime_init: None, db_uri: str, tmp_path: Path
) -> AsyncIterator[httpx.AsyncClient]:
    app = _app(db_uri, tmp_path, "")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        yield c


async def test_put_and_delete_bind_and_clear_a_connection(on_client: httpx.AsyncClient) -> None:
    project_id = (await on_client.post("/v1/projects", json={"name": "p"})).json()["id"]
    path = f"/v1/projects/{project_id}/connections/codex"

    put = await on_client.put(path, json={"codex_profile": "team-a"})
    assert put.status_code == 200
    assert put.json()["config"]["connections"]["codex"]["codex_profile"] == "team-a"

    deleted = await on_client.delete(path)
    assert deleted.status_code == 200
    assert deleted.json()["config"] == {}


async def test_routes_answer_404_before_the_body_is_parsed_while_off(
    off_client: httpx.AsyncClient,
) -> None:
    project_id = (await off_client.post("/v1/projects", json={"name": "p"})).json()["id"]
    path = f"/v1/projects/{project_id}/connections/codex"

    assert (await off_client.put(path, content=b"not json")).status_code == 404
    assert (await off_client.delete(path)).status_code == 404
