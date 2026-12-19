"""Managed connection key changes at the runner boundary."""

import pytest
from fastapi import FastAPI

from omnigent.managed_connections import ManagedConnections
from tests.server.routes.test_fork_connection_session_sweep import (
    _bound_project,
    _session,
    ended_runners,  # noqa: F401
)
from tests.server.routes.test_managed_connections_api import (
    BODY,
    _as,
    app_and_service,  # noqa: F401
)


@pytest.mark.parametrize("patch", [{"api_key": BODY["api_key"]}, {"budget_key": "reporting"}])
async def test_save_keeps_current_runner(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
    ended_runners: list[str],  # noqa: F811
    db_uri: str,
    patch: dict[str, str],
) -> None:
    app, service = app_and_service
    app.state.host_registry = object()
    async with _as(app, "root") as client:
        url = "/v1/managed-connections"
        connection = (await client.post(url, json=BODY)).json()["id"]
        project = await _bound_project(client, connection)
        _session(service, db_uri, owner="root", project_id=project, connection_id=connection)
        response = await client.patch(f"{url}/{connection}", json=patch)
        assert response.status_code == 200
        assert ended_runners == []
        assert "sessions" not in response.json()
