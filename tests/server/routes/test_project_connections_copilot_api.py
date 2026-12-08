"""Binding a project's Copilot connection through ``/v1/projects/{id}/connections/copilot``."""

from __future__ import annotations

from fastapi import FastAPI

from omnigent.managed_connections import ManagedConnections
from tests.server.routes.test_managed_connections_api import (  # noqa: F401 - fixture
    BODY,
    KEY,
    _as,
    app_and_service,
)


async def test_a_project_binds_a_copilot_connection_and_only_a_managed_one(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811  (imported fixture)
) -> None:
    app, _ = app_and_service
    async with _as(app, "alice") as alice:
        created = await alice.post(
            "/v1/managed-connections", json={**BODY, "harnesses": ["copilot"]}
        )
        assert created.status_code == 200, created.text
        assert created.json()["harnesses"] == ["copilot"]
        connection = created.json()["id"]
        project = (await alice.post("/v1/projects", json={"name": "p"})).json()["id"]

        bound = await alice.put(
            f"/v1/projects/{project}/connections/copilot",
            json={"source": "managed", "connection_id": connection},
        )
        assert bound.status_code == 200, bound.text
        assert bound.json()["config"]["connections"]["copilot"]["connection_id"] == connection
        assert KEY not in bound.text

        native = await alice.put(
            f"/v1/projects/{project}/connections/copilot", json={"source": "harness-native"}
        )
        assert native.status_code == 400
        assert "must be a managed connection" in native.text

        # A Copilot-only connection cannot serve the Claude family.
        claude = await alice.put(
            f"/v1/projects/{project}/connections/claude",
            json={"source": "managed", "connection_id": connection},
        )
        assert claude.status_code == 400
