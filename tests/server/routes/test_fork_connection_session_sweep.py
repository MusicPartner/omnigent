"""A changed, deleted or unbound managed connection restarts or stops the sessions using it."""

from __future__ import annotations

import httpx
import pytest
from fastapi import FastAPI

from omnigent.managed_connections import ManagedConnections
from omnigent.project_binding import PROJECT_CONNECTION_NOTE_LABEL_KEY
from omnigent.project_connections import (
    MANAGED_CONNECTION_LABEL_KEY,
    PROJECT_CONNECTION_LABEL_KEY,
)
from omnigent.server.routes import sessions as sessions_facade
from omnigent.stores.host_store import HostStore
from omnigent.stores.permission_store.sqlalchemy_store import SqlAlchemyPermissionStore
from tests.server.routes.test_managed_connections_api import (  # noqa: F401
    BODY,
    HOST,
    _as,
    app_and_service,
)


@pytest.fixture()
def ended_runners(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Session ids whose host runner was stopped; the stop always succeeds."""
    ended: list[str] = []

    async def stop(session_id: str, *_args: object, **_kwargs: object) -> bool:
        ended.append(session_id)
        return True

    monkeypatch.setattr(sessions_facade, "_stop_session_host_runner", stop)
    return ended


def _session(
    service: ManagedConnections,
    db_uri: str,
    *,
    owner: str,
    project_id: str,
    connection_id: str,
    status: str = "idle",
) -> str:
    assert service.session_store is not None
    HostStore(db_uri).upsert_on_connect(HOST, "host", owner)
    conversation = service.session_store.create_conversation(
        host_id=HOST,
        workspace="/work",
        project_id=project_id,
        runner_id="runner-1",
        labels={
            PROJECT_CONNECTION_LABEL_KEY: "claude+isolated",
            MANAGED_CONNECTION_LABEL_KEY: connection_id,
        },
    )
    service.session_store.set_session_live_status(conversation.id, status)
    SqlAlchemyPermissionStore(db_uri).grant(owner, conversation.id, 4)
    return conversation.id


async def _bound_project(
    client: httpx.AsyncClient, connection_id: str, *, name: str = "p", enforce: bool = True
) -> str:
    managed = {"source": "managed", "connection_id": connection_id, "enforce": enforce}
    created = await client.post(
        "/v1/projects", json={"name": name, "config": {"connections": {"claude": managed}}}
    )
    return created.json()["id"]


async def test_a_changed_key_restarts_idle_sessions_and_leaves_busy_ones(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
    ended_runners: list[str],
    db_uri: str,
) -> None:
    app, service = app_and_service
    app.state.host_registry = object()
    async with _as(app, "alice") as alice:
        connection = (
            await alice.post("/v1/managed-connections", json={**BODY, "harnesses": ["claude"]})
        ).json()["id"]
        project = await _bound_project(alice, connection)
        idle = _session(
            service, db_uri, owner="alice", project_id=project, connection_id=connection
        )
        busy = _session(
            service,
            db_uri,
            owner="alice",
            project_id=project,
            connection_id=connection,
            status="running",
        )

        renamed = await alice.patch(f"/v1/managed-connections/{connection}", json={"name": "B"})
        assert "sessions" not in renamed.json()
        assert ended_runners == []

        changed = await alice.patch(
            f"/v1/managed-connections/{connection}", json={"api_key": "sk-live-new-key-123456"}
        )

    assert changed.json()["sessions"] == {
        "affected": 2,
        "restarted": 1,
        "stopped": 0,
        "kept_running": 1,
    }
    assert ended_runners == [idle]
    assert busy not in ended_runners


async def test_a_deleted_connection_stops_sessions_where_enforced_and_restarts_the_rest(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
    ended_runners: list[str],
    db_uri: str,
) -> None:
    app, service = app_and_service
    app.state.host_registry = object()
    async with _as(app, "alice") as alice:
        connection = (
            await alice.post("/v1/managed-connections", json={**BODY, "harnesses": ["claude"]})
        ).json()["id"]
        enforced = await _bound_project(alice, connection)
        relaxed = await _bound_project(alice, connection, name="relaxed", enforce=False)
        stopped = _session(
            service,
            db_uri,
            owner="alice",
            project_id=enforced,
            connection_id=connection,
            status="running",
        )
        restarted = _session(
            service, db_uri, owner="alice", project_id=relaxed, connection_id=connection
        )

        deleted = await alice.delete(f"/v1/managed-connections/{connection}")

    assert deleted.json()["sessions"] == {
        "affected": 2,
        "restarted": 1,
        "stopped": 1,
        "kept_running": 0,
    }
    assert sorted(ended_runners) == sorted([stopped, restarted])
    assert service.session_store is not None
    labels = service.session_store.get_conversation(stopped).labels
    assert "was deleted" in labels[PROJECT_CONNECTION_NOTE_LABEL_KEY]
    assert (
        PROJECT_CONNECTION_NOTE_LABEL_KEY
        not in service.session_store.get_conversation(restarted).labels
    )


async def test_unbinding_stops_only_that_projects_sessions(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
    ended_runners: list[str],
    db_uri: str,
) -> None:
    app, service = app_and_service
    app.state.host_registry = object()
    async with _as(app, "alice") as alice:
        connection = (
            await alice.post("/v1/managed-connections", json={**BODY, "harnesses": ["claude"]})
        ).json()["id"]
        unbound = await _bound_project(alice, connection)
        other = await _bound_project(alice, connection, name="other")
        gone = _session(
            service, db_uri, owner="alice", project_id=unbound, connection_id=connection
        )
        _session(service, db_uri, owner="alice", project_id=other, connection_id=connection)

        cleared = await alice.delete(f"/v1/projects/{unbound}/connections/claude")
        # Binding the same connection again changes nothing for its sessions.
        ended_runners.clear()
        managed = {"source": "managed", "connection_id": connection}
        rebound = await alice.put(f"/v1/projects/{other}/connections/claude", json=managed)

    assert cleared.json()["connection_sessions"] == {
        "affected": 1,
        "restarted": 0,
        "stopped": 1,
        "kept_running": 0,
    }
    assert ended_runners == []
    assert "connection_sessions" not in rebound.json()
    assert service.session_store is not None
    note = service.session_store.get_conversation(gone).labels[PROJECT_CONNECTION_NOTE_LABEL_KEY]
    assert "removed from its project" in note


async def test_rebinding_to_another_managed_connection_relabels_sessions_and_restarts_idle(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
    ended_runners: list[str],
    db_uri: str,
) -> None:
    app, service = app_and_service
    app.state.host_registry = object()
    assert service.session_store is not None
    async with _as(app, "alice") as alice:
        old, new = [
            (
                await alice.post(
                    "/v1/managed-connections", json={**BODY, "name": name, "harnesses": ["claude"]}
                )
            ).json()["id"]
            for name in ("old", "new")
        ]
        project = await _bound_project(alice, old)
        idle = _session(service, db_uri, owner="alice", project_id=project, connection_id=old)
        busy = _session(
            service, db_uri, owner="alice", project_id=project, connection_id=old, status="running"
        )
        service.session_store.set_labels(idle, {PROJECT_CONNECTION_NOTE_LABEL_KEY: "stale"})

        switched = await alice.put(
            f"/v1/projects/{project}/connections/claude",
            json={"source": "managed", "connection_id": new},
        )

    assert switched.json()["connection_sessions"] == {
        "affected": 2,
        "restarted": 1,
        "stopped": 0,
        "kept_running": 1,
        "relabelled": 2,
    }
    assert ended_runners == [idle]
    for session_id in (idle, busy):
        labels = service.session_store.get_conversation(session_id).labels
        assert labels[MANAGED_CONNECTION_LABEL_KEY] == new
        assert PROJECT_CONNECTION_NOTE_LABEL_KEY not in labels


async def test_rebinding_to_a_native_connection_stops_the_sessions(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
    ended_runners: list[str],
    db_uri: str,
) -> None:
    app, service = app_and_service
    app.state.host_registry = object()
    assert service.session_store is not None
    async with _as(app, "alice") as alice:
        connection = (
            await alice.post("/v1/managed-connections", json={**BODY, "harnesses": ["claude"]})
        ).json()["id"]
        project = await _bound_project(alice, connection)
        session = _session(
            service, db_uri, owner="alice", project_id=project, connection_id=connection
        )

        switched = await alice.put(
            f"/v1/projects/{project}/connections/claude",
            json={"claude_settings": "/settings.json"},
        )

    assert switched.json()["connection_sessions"] == {
        "affected": 1,
        "restarted": 0,
        "stopped": 1,
        "kept_running": 0,
    }
    assert ended_runners == [session]
    labels = service.session_store.get_conversation(session).labels
    assert "replaced in its project" in labels[PROJECT_CONNECTION_NOTE_LABEL_KEY]
    assert labels[MANAGED_CONNECTION_LABEL_KEY] == connection


async def test_a_session_whose_runner_cannot_be_ended_is_counted_as_kept_running(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
    db_uri: str,
) -> None:
    app, service = app_and_service  # its host is offline, so the runner cannot be ended
    async with _as(app, "alice") as alice:
        connection = (
            await alice.post("/v1/managed-connections", json={**BODY, "harnesses": ["claude"]})
        ).json()["id"]
        project = await _bound_project(alice, connection)
        _session(service, db_uri, owner="alice", project_id=project, connection_id=connection)

        changed = await alice.patch(
            f"/v1/managed-connections/{connection}", json={"api_key": "sk-live-new-key-123456"}
        )

    assert changed.json()["sessions"]["kept_running"] == 1
