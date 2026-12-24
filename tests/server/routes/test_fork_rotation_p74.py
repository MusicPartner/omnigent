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
