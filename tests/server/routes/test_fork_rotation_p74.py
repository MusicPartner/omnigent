"""Managed connection key changes at the runner boundary."""

from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI

from omnigent._wrapper_labels import CLAUDE_NATIVE_WRAPPER_VALUE, WRAPPER_LABEL_KEY
from omnigent.managed_connections import ManagedConnections
from omnigent.project_connections import (
    MANAGED_CONNECTION_LABEL_KEY,
    PROJECT_CONNECTION_LABEL_KEY,
)
from omnigent.stores.permission_store.sqlalchemy_store import SqlAlchemyPermissionStore
from tests.server.routes.test_fork_connection_session_sweep import (
    _bound_project,
    _session,
    ended_runners,  # noqa: F401
)
from tests.server.routes.test_managed_connections_api import (
    BODY,
    HOST,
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


@pytest.mark.parametrize("resting", ["idle", "failed"])
async def test_next_turn_after_reconnect_replaces_busy_runner_once(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
    ended_runners: list[str],  # noqa: F811
    db_uri: str,
    resting: str,
) -> None:
    from omnigent._fork import patches, rotation  # noqa: F401
    from omnigent.server.managed_connection_broker import resolve_managed_connection
    from omnigent.server.routes.sessions import routes_events
    from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore

    app, service = app_and_service
    app.state.host_registry = object()
    async with _as(app, "root") as client:
        url = "/v1/managed-connections"
        connection = (await client.post(url, json=BODY)).json()["id"]
        project = await _bound_project(client, connection)
        sid = _session(
            service,
            db_uri,
            owner="root",
            project_id=project,
            connection_id=connection,
            status="running",
        )
        response = await client.patch(f"{url}/{connection}", json={"api_key": "replacement"})
        assert response.json()["sessions"]["kept_running"] == 1

    patches.apply_to(routes_events)
    store = SqlAlchemyConversationStore(db_uri)
    for status, expected in [("running", False), (resting, True), ("idle", False)]:
        store.set_session_live_status(sid, status)
        conv = store.get_conversation(sid)
        assert conv is not None
        refresh = await routes_events._maybe_wake_stale_resumable_managed_sandbox(
            session_id=sid, conv=conv, app_state=app.state, conversation_store=store
        )
        assert refresh is expected
        if status == "running":
            assert ended_runners == []
        if refresh:
            assert store.get_runner_ids([sid])[sid] is None
            store.set_runner_id(sid, "runner-2")
            delivered = await resolve_managed_connection(
                "root",
                store=service,
                session_id=sid,
                connection_id=connection,
                host_id=conv.host_id,
            )
            assert delivered and delivered["api_key"] == "replacement"
    assert ended_runners == [sid]


@pytest.mark.parametrize("on_the_key", ["root", "sub-agent"])
async def test_a_runner_is_kept_while_a_sub_agent_in_it_works(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
    ended_runners: list[str],  # noqa: F811
    db_uri: str,
    on_the_key: str,
) -> None:
    """A terminal agent's root reads idle while its sub-agent runs in the same runner."""
    from omnigent._fork import patches, rotation  # noqa: F401
    from omnigent.server.routes.sessions import routes_events

    app, service = app_and_service
    app.state.host_registry = object()
    store = service.session_store
    assert store is not None
    patches.apply_to(routes_events)
    async with _as(app, "root") as client:
        url = "/v1/managed-connections"
        connection = (await client.post(url, json=BODY)).json()["id"]
        labels = {
            PROJECT_CONNECTION_LABEL_KEY: "claude+isolated",
            MANAGED_CONNECTION_LABEL_KEY: connection,
        }
        root = store.create_conversation(
            host_id=HOST,
            workspace="/work",
            runner_id="runner-1",
            labels=labels if on_the_key == "root" else {},
        ).id
        SqlAlchemyPermissionStore(db_uri).grant("root", root, 4)
        child = store.create_conversation(
            kind="sub_agent",
            parent_conversation_id=root,
            runner_id="runner-1",
            labels=labels if on_the_key == "sub-agent" else {},
        ).id
        store.set_session_live_status(root, "idle")
        store.set_session_live_status(child, "running")
        response = await client.patch(f"{url}/{connection}", json={"api_key": "replacement"})
        assert response.status_code == 200, response.text

    async def next_message_to_the_root() -> bool:
        conv = store.get_conversation(root)
        assert conv is not None
        return await routes_events._maybe_wake_stale_resumable_managed_sandbox(
            session_id=root, conv=conv, app_state=app.state, conversation_store=store
        )

    assert not await next_message_to_the_root()
    assert ended_runners == []

    store.set_session_live_status(child, "idle")
    assert await next_message_to_the_root()
    assert ended_runners == [root]


_SETTINGS = "web/src/components/connections/ProjectConnectionsSection.tsx"


async def test_the_switch_says_what_happens_to_sessions_without_the_connection(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
    ended_runners: list[str],  # noqa: F811
    db_uri: str,
) -> None:
    """Change the sentence with the behaviour: a terminal ends at its next message, and neither
    a terminal nor an SDK agent starts again."""
    from omnigent._fork import patches, rotation  # noqa: F401
    from omnigent._fork.project_connection_enforce import refuse_enforced_start
    from omnigent.project_connections import ENFORCED_FAMILIES_LABEL_KEY, ProjectConnectionError
    from omnigent.runner.harness_connection import spawn_contribution
    from omnigent.runtime.launch_contributions import LaunchRequest, LaunchStage
    from omnigent.server.routes.sessions import routes_events

    said = "Running sessions without it stop at their next message."
    assert said in (Path(__file__).parents[3] / _SETTINGS).read_text(encoding="utf-8")

    app, service = app_and_service
    app.state.host_registry = object()
    store = service.session_store
    assert store is not None
    async with _as(app, "root") as client:
        body = {**BODY, "harnesses": ["claude"]}
        connection = (await client.post("/v1/managed-connections", json=body)).json()["id"]
        project = await _bound_project(client, connection, enforce=False)
        session = store.create_conversation(
            host_id=HOST,
            workspace="/work",
            runner_id="runner-1",
            project_id=project,
            labels={WRAPPER_LABEL_KEY: CLAUDE_NATIVE_WRAPPER_VALUE},
        ).id
        managed = {"source": "managed", "connection_id": connection, "enforce": True}
        answer = await client.put(f"/v1/projects/{project}/connections/claude", json=managed)
        assert answer.status_code == 200, answer.text

    # The next message ends the terminal's runner; only a new start could answer it.
    patches.apply_to(routes_events)
    assert await routes_events._maybe_wake_stale_resumable_managed_sandbox(
        session_id=session,
        conv=store.get_conversation(session),
        app_state=app.state,
        conversation_store=store,
    )
    assert ended_runners == [session]
    with pytest.raises(ProjectConnectionError, match="Start a new session"):
        refuse_enforced_start("claude", [], routed=False)
    # An SDK agent's program is not ended, but it does not start again.
    spec = SimpleNamespace(executor=SimpleNamespace(config={}, auth=None))
    labels = {ENFORCED_FAMILIES_LABEL_KEY: "claude"}
    with pytest.raises(ProjectConnectionError, match="Start a new session"):
        spawn_contribution(
            LaunchRequest(
                LaunchStage.WORKER_SPAWN,
                "claude-sdk",
                "claude-sdk",
                session,
                None,
                spec,
                labels=labels,
            )
        )
