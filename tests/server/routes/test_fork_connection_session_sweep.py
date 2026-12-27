"""A changed, deleted or unbound managed connection restarts or stops the sessions using it."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from omnigent._wrapper_labels import (
    CLAUDE_NATIVE_WRAPPER_VALUE,
    CODEX_NATIVE_WRAPPER_VALUE,
    WRAPPER_LABEL_KEY,
)
from omnigent.db.utils import builtin_agent_id
from omnigent.managed_connections import ManagedConnections
from omnigent.project_binding import PROJECT_CONNECTION_NOTE_LABEL_KEY
from omnigent.project_connections import (
    MANAGED_CONNECTION_LABEL_KEY,
    PROJECT_CONNECTION_LABEL_KEY,
)
from omnigent.server import connection_session_sweep
from omnigent.server.connection_session_sweep import STALE_RUNNER_LABEL
from omnigent.server.managed_connection_broker import resolve_managed_connection
from omnigent.server.routes import sessions as sessions_facade
from omnigent.stores.host_store import HostStore
from omnigent.stores.permission_store.sqlalchemy_store import SqlAlchemyPermissionStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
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
    agent_id: str | None = None,
) -> str:
    assert service.session_store is not None
    HostStore(db_uri).upsert_on_connect(HOST, "host", owner)
    conversation = service.session_store.create_conversation(
        agent_id=agent_id,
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


async def test_a_changed_key_reaches_a_session_whose_last_turn_failed(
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
        failed = _session(
            service,
            db_uri,
            owner="alice",
            project_id=project,
            connection_id=connection,
            status="failed",
        )
        changed = await alice.patch(
            f"/v1/managed-connections/{connection}", json={"api_key": "sk-live-new-key-123456"}
        )

    assert changed.json()["sessions"]["restarted"] == 1
    assert ended_runners == [failed]


async def test_a_busy_session_leaves_a_deleted_connection_at_its_next_turn(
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
        relaxed = await _bound_project(alice, connection, enforce=False)
        busy = _session(
            service,
            db_uri,
            owner="alice",
            project_id=relaxed,
            connection_id=connection,
            status="running",
        )
        deleted = await alice.delete(f"/v1/managed-connections/{connection}")

    assert deleted.json()["sessions"]["kept_running"] == 1
    assert ended_runners == []
    assert service.session_store is not None
    assert service.session_store.get_conversation(busy).labels[STALE_RUNNER_LABEL] == "runner-1"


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
    assert "was stopped" in labels[PROJECT_CONNECTION_NOTE_LABEL_KEY]
    labels = service.session_store.get_conversation(restarted).labels
    assert "the sign-in of its host" in labels[PROJECT_CONNECTION_NOTE_LABEL_KEY]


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


async def test_a_refused_binding_to_the_hosts_configuration_leaves_the_sessions_running(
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

    assert switched.status_code == 400
    assert ended_runners == []
    labels = service.session_store.get_conversation(session).labels
    assert PROJECT_CONNECTION_NOTE_LABEL_KEY not in labels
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
        session = _session(
            service, db_uri, owner="alice", project_id=project, connection_id=connection
        )

        changed = await alice.patch(
            f"/v1/managed-connections/{connection}", json={"api_key": "sk-live-new-key-123456"}
        )
        deleted = await alice.delete(f"/v1/managed-connections/{connection}")

    assert changed.json()["sessions"]["kept_running"] == 1
    assert deleted.json()["sessions"]["kept_running"] == 1
    # Its harness still runs, so nothing says that the session was stopped.
    assert service.session_store is not None
    labels = service.session_store.get_conversation(session).labels
    assert PROJECT_CONNECTION_NOTE_LABEL_KEY not in labels
    # When its host is back, the next turn does not use that runner again.
    assert labels[STALE_RUNNER_LABEL] == "runner-1"


async def test_a_web_style_save_that_changes_nothing_does_not_restart_sessions(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
    ended_runners: list[str],
    db_uri: str,
) -> None:
    app, service = app_and_service
    app.state.host_registry = object()
    async with _as(app, "alice") as alice:
        created = (
            await alice.post("/v1/managed-connections", json={**BODY, "harnesses": ["claude"]})
        ).json()
        project = await _bound_project(alice, created["id"])
        _session(service, db_uri, owner="alice", project_id=project, connection_id=created["id"])

        # The form sends every gateway field back with the new name.
        form = {
            "name": "Renamed",
            "gateway_url": created["gateway_url"],
            "backend": created["backend"],
            "route": created["route"],
            "models": created["models"],
            "harnesses": created["harnesses"],
        }
        renamed = await alice.patch(f"/v1/managed-connections/{created['id']}", json=form)

    assert renamed.json()["name"] == "Renamed"
    assert "sessions" not in renamed.json()
    assert ended_runners == []


@pytest.mark.parametrize("model", ["gateway-model", None])
@pytest.mark.parametrize(
    ("removed", "said"),
    [
        ("/v1/projects/{project}/connections/claude", "removed from its project"),
        ("/v1/managed-connections/{connection}", "connection this session used was deleted"),
        ("/v1/projects/{project}", "project this session belonged to was deleted"),
    ],
    ids=["unbound", "deleted", "project-deleted"],
)
async def test_a_non_enforced_session_restarts_on_the_hosts_own_login(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
    ended_runners: list[str],
    db_uri: str,
    removed: str,
    said: str,
    model: str | None,
) -> None:
    app, service = app_and_service
    app.state.host_registry = object()
    store = service.session_store
    assert store is not None
    async with _as(app, "alice") as alice:
        connection = (
            await alice.post("/v1/managed-connections", json={**BODY, "harnesses": ["claude"]})
        ).json()["id"]
        relaxed = await _bound_project(alice, connection, enforce=False)
        session = _session(
            service, db_uri, owner="alice", project_id=relaxed, connection_id=connection
        )
        store.update_conversation(session, model_override=model)

        await alice.delete(removed.format(project=relaxed, connection=connection))

    assert ended_runners == [session]
    conversation = store.get_conversation(session)
    assert MANAGED_CONNECTION_LABEL_KEY not in conversation.labels
    assert PROJECT_CONNECTION_LABEL_KEY not in conversation.labels
    note = conversation.labels[PROJECT_CONNECTION_NOTE_LABEL_KEY]
    assert said in note and "the sign-in of its host" in note
    # The connection's model name means nothing to the host's own login.
    assert conversation.model_override is None
    assert ("model" in note) == (model is not None)
    assert len(note) <= 256  # the label column


async def test_deleting_a_project_does_not_tell_its_sessions_to_bind_a_connection_to_it(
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
        enforced = await _bound_project(alice, connection)
        relaxed = await _bound_project(alice, connection, name="relaxed", enforce=False)
        stopped = _session(
            service, db_uri, owner="alice", project_id=enforced, connection_id=connection
        )
        restarted = _session(
            service, db_uri, owner="alice", project_id=relaxed, connection_id=connection
        )

        assert (await alice.delete(f"/v1/projects/{enforced}")).status_code == 200
        assert (await alice.delete(f"/v1/projects/{relaxed}")).status_code == 200

    store = service.session_store
    note = store.get_conversation(stopped).labels[PROJECT_CONNECTION_NOTE_LABEL_KEY]
    assert "was deleted" in note
    assert "Bind" not in note
    assert MANAGED_CONNECTION_LABEL_KEY not in store.get_conversation(restarted).labels
    assert sorted(ended_runners) == sorted([stopped, restarted])


async def test_a_refused_project_delete_leaves_its_sessions_untouched(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
    ended_runners: list[str],
    monkeypatch: pytest.MonkeyPatch,
    db_uri: str,
) -> None:
    app, service = app_and_service
    app.state.host_registry = object()
    assert service.session_store is not None
    async with _as(app, "alice") as alice:
        connection = (
            await alice.post("/v1/managed-connections", json={**BODY, "harnesses": ["claude"]})
        ).json()["id"]
        project = await _bound_project(alice, connection, enforce=False)
        session = _session(
            service, db_uri, owner="alice", project_id=project, connection_id=connection
        )

        monkeypatch.setattr(SqlAlchemyProjectStore, "delete", lambda *args, **kwargs: False)
        assert (await alice.delete(f"/v1/projects/{project}")).status_code == 404

    labels = service.session_store.get_conversation(session).labels
    assert labels[MANAGED_CONNECTION_LABEL_KEY] == connection
    assert ended_runners == []


async def test_a_failed_runner_stop_leaves_no_stop_note(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    db_uri: str,
) -> None:
    app, service = app_and_service
    app.state.host_registry = object()
    assert service.session_store is not None

    async def fail(*_args: object, **_kwargs: object) -> bool:
        raise RuntimeError("host unreachable")

    monkeypatch.setattr(sessions_facade, "_stop_session_host_runner", fail)
    async with _as(app, "alice") as alice:
        connection = (
            await alice.post("/v1/managed-connections", json={**BODY, "harnesses": ["claude"]})
        ).json()["id"]
        project = await _bound_project(alice, connection)
        session = _session(
            service, db_uri, owner="alice", project_id=project, connection_id=connection
        )

        cleared = await alice.delete(f"/v1/projects/{project}/connections/claude")

    assert cleared.json()["connection_sessions"]["kept_running"] == 1
    assert (
        PROJECT_CONNECTION_NOTE_LABEL_KEY
        not in service.session_store.get_conversation(session).labels
    )


async def test_a_session_that_started_a_turn_during_the_sweep_is_left_running(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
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
        sessions = sorted(
            _session(service, db_uri, owner="alice", project_id=project, connection_id=connection)
            for _ in range(2)
        )
        ended: list[str] = []

        async def stop(session_id: str, *_args: object, **_kwargs: object) -> bool:
            ended.append(session_id)
            # The next session starts a turn while this one is being ended.
            service.session_store.set_session_live_status(sessions[1], "running")
            return True

        monkeypatch.setattr(sessions_facade, "_stop_session_host_runner", stop)
        changed = await alice.patch(
            f"/v1/managed-connections/{connection}", json={"api_key": "sk-live-new-key-123456"}
        )

    assert ended == [sessions[0]]
    assert changed.json()["sessions"]["kept_running"] == 1


async def test_a_model_picked_during_the_sweep_leaves_with_the_connection(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    db_uri: str,
) -> None:
    app, service = app_and_service
    app.state.host_registry = object()
    store = service.session_store
    assert store is not None
    async with _as(app, "alice") as alice:
        connection = (
            await alice.post("/v1/managed-connections", json={**BODY, "harnesses": ["claude"]})
        ).json()["id"]
        project = await _bound_project(alice, connection, enforce=False)
        sessions = sorted(
            _session(service, db_uri, owner="alice", project_id=project, connection_id=connection)
            for _ in range(2)
        )

        async def stop(session_id: str, *_args: object, **_kwargs: object) -> bool:
            # A model is picked for the next session while this one is being ended.
            if session_id == sessions[0]:
                store.update_conversation(sessions[1], model_override="connection-model")
            return True

        monkeypatch.setattr(sessions_facade, "_stop_session_host_runner", stop)
        await alice.delete(f"/v1/managed-connections/{connection}")

    assert store.get_conversation(sessions[1]).model_override is None


async def test_patching_a_projects_connections_sweeps_like_the_family_routes(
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
        session = _session(
            service, db_uri, owner="alice", project_id=project, connection_id=connection
        )

        patched = await alice.patch(
            f"/v1/projects/{project}", json={"config": {"connections": None}}
        )

    assert ended_runners == [session]
    assert patched.json()["connection_sessions"]["stopped"] == 1


async def _two_family_project(
    client: httpx.AsyncClient, connection: str, *, codex_enforce: bool
) -> str:
    managed = {"source": "managed", "connection_id": connection}
    config = {
        "connections": {
            "claude": {**managed, "enforce": True},
            "codex": {**managed, "enforce": codex_enforce},
        }
    }
    created = await client.post("/v1/projects", json={"name": "two", "config": config})
    return created.json()["id"]


@pytest.mark.parametrize("codex_enforce", [False, True])
async def test_unbinding_one_family_leaves_the_other_familys_session_alone(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
    ended_runners: list[str],
    db_uri: str,
    codex_enforce: bool,
) -> None:
    app, service = app_and_service
    app.state.host_registry = object()
    async with _as(app, "alice") as alice:
        connection = (
            await alice.post(
                "/v1/managed-connections", json={**BODY, "harnesses": ["claude", "codex"]}
            )
        ).json()["id"]
        project = await _two_family_project(alice, connection, codex_enforce=codex_enforce)
        claude_session = _session(
            service, db_uri, owner="alice", project_id=project, connection_id=connection
        )

        cleared = await alice.delete(f"/v1/projects/{project}/connections/codex")

    labels = service.session_store.get_conversation(claude_session).labels
    assert MANAGED_CONNECTION_LABEL_KEY in labels
    assert PROJECT_CONNECTION_LABEL_KEY in labels
    assert PROJECT_CONNECTION_NOTE_LABEL_KEY not in labels
    assert ended_runners == []
    assert cleared.status_code == 200, cleared.text


@pytest.mark.parametrize("bind_another", [True, False])
async def test_binding_a_connection_again_takes_the_stopped_sessions_along(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
    ended_runners: list[str],
    db_uri: str,
    bind_another: bool,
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
        elsewhere = await _bound_project(alice, old, name="other")
        stopped = _session(service, db_uri, owner="alice", project_id=project, connection_id=old)
        other = _session(service, db_uri, owner="alice", project_id=elsewhere, connection_id=old)
        await alice.delete(f"/v1/projects/{project}/connections/claude")
        bound = new if bind_another else old

        await alice.put(
            f"/v1/projects/{project}/connections/claude",
            json={"source": "managed", "connection_id": bound},
        )

    labels = service.session_store.get_conversation(stopped).labels
    assert labels[MANAGED_CONNECTION_LABEL_KEY] == bound
    assert PROJECT_CONNECTION_NOTE_LABEL_KEY not in labels
    assert labels.get(STALE_RUNNER_LABEL) == ("runner-1" if bind_another else None)
    assert (
        service.session_store.get_conversation(other).labels[MANAGED_CONNECTION_LABEL_KEY] == old
    )


@pytest.mark.parametrize("target_binds", ["another", "the same", "none"])
async def test_a_session_moved_to_another_project_leaves_the_runner_with_the_old_key(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
    ended_runners: list[str],
    db_uri: str,
    target_binds: str,
) -> None:
    app, service = app_and_service
    app.state.host_registry = object()
    store = service.session_store
    assert store is not None
    async with _as(app, "alice") as alice:
        one, two = [
            (
                await alice.post(
                    "/v1/managed-connections", json={**BODY, "name": name, "harnesses": ["claude"]}
                )
            ).json()["id"]
            for name in ("one", "two")
        ]
        source = await _bound_project(alice, one)
        if target_binds == "none":
            target = (await alice.post("/v1/projects", json={"name": "target"})).json()["id"]
        else:
            bound = two if target_binds == "another" else one
            target = await _bound_project(alice, bound, name="target")
        session = _session(
            service,
            db_uri,
            owner="alice",
            project_id=source,
            connection_id=one,
            agent_id=builtin_agent_id("claude-native-ui"),
        )
        child = store.create_conversation(
            kind="sub_agent",
            parent_conversation_id=session,
            runner_id="runner-1",
            labels=dict(store.get_conversation(session).labels),
        ).id

        moved = await alice.patch(f"/v1/sessions/{session}", json={"project_id": target})

    assert moved.status_code == 200, moved.text
    expected = two if target_binds == "another" else one
    for moved_id in (session, child):
        labels = store.get_conversation(moved_id).labels
        assert labels[MANAGED_CONNECTION_LABEL_KEY] == expected
        assert (PROJECT_CONNECTION_NOTE_LABEL_KEY in labels) == (target_binds == "none")
    assert store.get_conversation(session).labels[STALE_RUNNER_LABEL] == "runner-1"


async def test_a_changed_key_of_a_sub_agents_connection_replaces_its_roots_runner(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
    ended_runners: list[str],
    db_uri: str,
) -> None:
    """The sub-agent has no host binding and runs in the runner of a root on another login."""
    app, service = app_and_service
    app.state.host_registry = object()
    store = service.session_store
    assert store is not None
    HostStore(db_uri).upsert_on_connect(HOST, "host", "alice")
    async with _as(app, "alice") as alice:
        connection = (
            await alice.post("/v1/managed-connections", json={**BODY, "harnesses": ["claude"]})
        ).json()["id"]
        root = store.create_conversation(host_id=HOST, workspace="/work", runner_id="runner-1").id
        SqlAlchemyPermissionStore(db_uri).grant("alice", root, 4)
        store.create_conversation(
            kind="sub_agent",
            parent_conversation_id=root,
            runner_id="runner-1",
            labels={
                PROJECT_CONNECTION_LABEL_KEY: "claude+isolated",
                MANAGED_CONNECTION_LABEL_KEY: connection,
            },
        )

        changed = await alice.patch(
            f"/v1/managed-connections/{connection}", json={"api_key": "sk-live-new-key-123456"}
        )

    assert changed.status_code == 200, changed.text
    assert store.get_conversation(root).labels[STALE_RUNNER_LABEL] == "runner-1"
    assert ended_runners == []  # the root is told at its next turn


@pytest.mark.parametrize("has_runner", [True, False])
async def test_an_archived_session_is_passed_over_only_when_no_runner_can_hold_the_old_key(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
    ended_runners: list[str],
    monkeypatch: pytest.MonkeyPatch,
    db_uri: str,
    has_runner: bool,
) -> None:
    app, service = app_and_service
    app.state.host_registry = object()
    store = service.session_store
    assert store is not None
    async with _as(app, "root") as client:
        connection = (await client.post("/v1/managed-connections", json=BODY)).json()["id"]
        project = await _bound_project(client, connection)
        session = _session(
            service, db_uri, owner="root", project_id=project, connection_id=connection
        )
        if not has_runner:
            store.clear_runner_id(session, expected_binding=store.get_conversation(session))
        # Nothing was heard from the runner: that alone does not prove that it ended.
        store.update_conversation(session, archived=True)
        reads: list[str] = []
        read = store.get_conversation
        monkeypatch.setattr(
            store,
            "get_conversation",
            lambda sid, **kwargs: reads.append(sid) or read(sid, **kwargs),
        )

        changed = await client.patch(
            f"/v1/managed-connections/{connection}", json={"api_key": "sk-live-new-key-123456"}
        )

    assert ended_runners == ([session] if has_runner else [])
    assert reads == ([session] if has_runner else [])
    assert changed.json()["sessions"] == {
        "affected": 1,
        "restarted": int(has_runner),
        "stopped": 0,
        "kept_running": int(not has_runner),
    }
    # The runner a later start launches asks for the key, and gets the new one.
    store.update_conversation(session, archived=False)
    store.set_runner_id(session, "runner-2")
    delivered = await resolve_managed_connection(
        "root", store=service, session_id=session, connection_id=connection, host_id=HOST
    )
    assert delivered and delivered["api_key"] == "sk-live-new-key-123456"


async def test_slow_stops_overlap_up_to_a_limit_in_the_order_of_the_sessions(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    db_uri: str,
) -> None:
    limit = 3
    monkeypatch.setattr(connection_session_sweep, "_STOPS_AT_ONCE", limit)
    app, service = app_and_service
    app.state.host_registry = object()
    told: list[str] = []
    running = most = 0

    async def stop(session_id: str, *_args: object, **_kwargs: object) -> bool:
        nonlocal running, most
        told.append(session_id)
        running += 1
        most = max(most, running)
        await asyncio.sleep(0.2)
        running -= 1
        if len(told) > 1 and session_id == told[1]:
            raise RuntimeError("host connection lost")
        return session_id != told[0]

    monkeypatch.setattr(sessions_facade, "_stop_session_host_runner", stop)
    async with _as(app, "alice") as alice:
        connection = (
            await alice.post("/v1/managed-connections", json={**BODY, "harnesses": ["claude"]})
        ).json()["id"]
        project = await _bound_project(alice, connection)
        sessions = sorted(
            _session(service, db_uri, owner="alice", project_id=project, connection_id=connection)
            for _ in range(7)
        )

        deleted = await alice.delete(f"/v1/managed-connections/{connection}")

    assert told == sessions
    assert most == limit
    assert deleted.json()["sessions"] == {
        "affected": 7,
        "restarted": 0,
        "stopped": 5,
        "kept_running": 2,
    }
    # Only a session whose stop succeeded says that it was stopped.
    assert service.session_store is not None
    noted = [
        PROJECT_CONNECTION_NOTE_LABEL_KEY in service.session_store.get_conversation(sid).labels
        for sid in sessions
    ]
    assert noted == [False, False, True, True, True, True, True]


async def test_a_key_of_several_families_lists_the_sessions_once(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
    ended_runners: list[str],
    monkeypatch: pytest.MonkeyPatch,
    db_uri: str,
) -> None:
    app, service = app_and_service
    app.state.host_registry = object()
    lists: list[str] = []
    list_ids = connection_session_sweep.session_ids_on_connection

    def counted(store: object, connection_id: str, **kwargs: str | None) -> list[str]:
        lists.append(connection_id)
        return list_ids(store, connection_id, **kwargs)

    async with _as(app, "alice") as alice:
        connection = (
            await alice.post(
                "/v1/managed-connections", json={**BODY, "harnesses": ["claude", "codex"]}
            )
        ).json()["id"]
        project = await _two_family_project(alice, connection, codex_enforce=True)
        session = _session(
            service, db_uri, owner="alice", project_id=project, connection_id=connection
        )
        monkeypatch.setattr(connection_session_sweep, "session_ids_on_connection", counted)
        monkeypatch.setattr(
            "omnigent.server.routes.managed_connections.families_to_restart",
            lambda *_args: {"claude", "codex"},
        )

        changed = await alice.patch(
            f"/v1/managed-connections/{connection}", json={"api_key": "sk-live-new-key-123456"}
        )

    assert lists == [connection]
    assert ended_runners == [session]
    assert changed.json()["sessions"]["restarted"] == 1


@pytest.mark.parametrize("route", ["family", "project"])
async def test_a_project_that_starts_to_enforce_replaces_the_runners_without_the_connection(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
    ended_runners: list[str],
    db_uri: str,
    route: str,
) -> None:
    """Those terminals run on the host's own login until a new runner checks the project."""
    app, service = app_and_service
    app.state.host_registry = object()
    store = service.session_store
    assert store is not None
    async with _as(app, "alice") as alice:
        connection = (
            await alice.post("/v1/managed-connections", json={**BODY, "harnesses": ["claude"]})
        ).json()["id"]
        project = await _bound_project(alice, connection, enforce=False)
        routed = _session(
            service, db_uri, owner="alice", project_id=project, connection_id=connection
        )
        store.set_labels(routed, {WRAPPER_LABEL_KEY: CLAUDE_NATIVE_WRAPPER_VALUE})

        def without(labels: dict[str, str], **filed: Any) -> str:
            created = store.create_conversation(
                host_id=HOST, workspace="/work", runner_id="runner-2", labels=labels, **filed
            )
            return created.id

        claude = {WRAPPER_LABEL_KEY: CLAUDE_NATIVE_WRAPPER_VALUE}
        terminal = without(claude, project_id=project)
        child = without(claude, parent_conversation_id=terminal)
        others = [
            routed,
            without({WRAPPER_LABEL_KEY: CODEX_NATIVE_WRAPPER_VALUE}, project_id=project),
            without({}, project_id=project),
            without(claude),
        ]

        async def bind(enforce: bool) -> None:
            managed = {"source": "managed", "connection_id": connection, "enforce": enforce}
            if route == "family":
                url, body = f"/v1/projects/{project}/connections/claude", managed
                answer = await alice.put(url, json=body)
            else:
                config = {"connections": {"claude": managed}}
                answer = await alice.patch(f"/v1/projects/{project}", json={"config": config})
            assert answer.status_code == 200, answer.text

        def marked() -> list[str]:
            found = store.get_conversations([terminal, child, *others]).values()
            return [row.id for row in found if STALE_RUNNER_LABEL in row.labels]

        await bind(False)
        assert marked() == []
        await bind(True)
        assert sorted(marked()) == sorted([terminal, child])

        # Saving the enforced connection again does not replace the runners again.
        for session in (terminal, child):
            store.delete_label(session, STALE_RUNNER_LABEL)
        await bind(True)
        assert marked() == []
    assert ended_runners == []  # a turn in progress is not cut off
