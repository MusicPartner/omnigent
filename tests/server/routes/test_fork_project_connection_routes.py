"""The fork server seam mounts the project connection routes beside the projects router."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from omnigent.factory.project_settings import SqlAlchemyFactorySettingsStore
from omnigent.planes.routes import iter_effective_routes
from omnigent.server.routes import projects
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.server.routes.test_project_connections_api import _app

_PATH = "/v1/projects/{project_id}/connections/{family}"


def test_app_carries_the_connection_routes_tagged_as_projects(
    db_uri: str, tmp_path: Path, runtime_init: None
) -> None:
    app = _app(db_uri, tmp_path)
    routes = [r for r in iter_effective_routes(app.routes) if r.path == _PATH]

    assert {method for route in routes for method in route.methods} == {"PUT", "DELETE"}
    assert {tag for route in routes for tag in route.tags} == {"projects"}


@pytest.mark.parametrize("factory_gate_present", [True, False], ids=["off", "missing"])
async def test_a_saved_factory_opt_in_does_not_block_a_config_update_while_factory_is_off(
    db_uri: str,
    tmp_path: Path,
    runtime_init: None,
    monkeypatch: pytest.MonkeyPatch,
    factory_gate_present: bool,
) -> None:
    """As upstream's test, but the project is read first: its connections must stay."""
    app = _app(db_uri, tmp_path)
    if factory_gate_present:
        app.state.factory_enabled_for = lambda _user_id: False
    else:
        del app.state.factory_enabled_for
    binding = {"codex": {"source": "managed", "connection_id": "c" * 32}}
    config = {"host_id": "host_abc", "connections": binding}
    project_id = SqlAlchemyProjectStore(db_uri).create("d" * 32, "p", None, config).id
    changes = {"enabled": True}
    SqlAlchemyFactorySettingsStore(db_uri).update(project_id, actor_user_id=None, changes=changes)
    monkeypatch.setattr(projects, "validate_factory_project_runtime_config", None)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        repaired = await client.patch(
            f"/v1/projects/{project_id}", json={"config": {"host_id": "host_other"}}
        )
    assert repaired.status_code == 200, repaired.text
    assert repaired.json()["config"]["host_id"] == "host_other"
    assert repaired.json()["config"]["connections"] == binding
