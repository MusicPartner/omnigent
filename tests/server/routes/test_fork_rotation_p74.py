"""Managed connection key changes at the runner boundary."""

import asyncio
import json
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI

from omnigent._wrapper_labels import CLAUDE_NATIVE_WRAPPER_VALUE, WRAPPER_LABEL_KEY
from omnigent.managed_connections import ManagedConnections
from omnigent.project_connections import (
    MANAGED_CONNECTION_LABEL_KEY,
    PROJECT_CONNECTION_LABEL_KEY,
)
from omnigent.runner.routing import RunnerRouter
from omnigent.runner.session_init_protocol import SESSION_INIT_PAYLOAD_KEY
from omnigent.stores.host_store import HostStore
from omnigent.stores.permission_store.sqlalchemy_store import SqlAlchemyPermissionStore
from tests.server.helpers import create_test_agent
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


@pytest.mark.parametrize(
    "kind", ["own host", "no host", "codex", "side chat", "claude terminals", "set-up fails"]
)
@pytest.mark.parametrize("root_status", ["idle", "running"])
async def test_a_message_to_a_sub_agent_does_not_use_the_roots_old_key(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
    ended_runners: list[str],  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    root_status: str,
) -> None:
    """The sub-agent works in its root's runner, and the root has had no turn since.

    A Codex sub-agent or side chat is a thread of the root's own Codex, which would end.
    """
    from omnigent._fork import patches, rotation  # noqa: F401
    from omnigent.harnesses.codex_native.side_chat import SIDE_CHAT_DISPLAY_NAME
    from omnigent.server.connection_session_sweep import STALE_RUNNER_LABEL
    from omnigent.server.routes import sessions as sessions_facade
    from omnigent.server.routes._sessions import orchestration
    from omnigent.server.routes._sessions.common import _session_status_cache
    from omnigent.server.routes._sessions.helpers import _codex_subagent_labels_from_body
    from omnigent.server.routes.sessions import routes_events
    from omnigent.server.schemas import SessionEventInput

    app, service = app_and_service
    store = service.session_store
    assert store is not None
    app.state.host_registry = SimpleNamespace(get=lambda _host: object())
    app.state.tunnel_registry = None
    patches.apply_to(routes_events)
    async with _as(app, "root") as http:
        agent = await create_test_agent(http)
    HostStore(db_uri).upsert_on_connect(HOST, "host", "root")
    root = store.create_conversation(
        agent_id=agent["id"], host_id=HOST, workspace="/work", runner_id="runner-1"
    ).id
    SqlAlchemyPermissionStore(db_uri).grant("root", root, 4)
    child = store.create_conversation(
        agent_id=agent["id"],
        kind="sub_agent",
        parent_conversation_id=root,
        runner_id="runner-1",
        **({"host_id": HOST, "workspace": "/work"} if kind == "own host" else {}),
    ).id
    in_the_roots_codex = kind in ("codex", "side chat")
    if in_the_roots_codex:
        nickname = SIDE_CHAT_DISPLAY_NAME if kind == "side chat" else "Ada"
        start = {"thread_id": "thread", "agent_nickname": nickname}
        event = SessionEventInput(type="external_codex_subagent_start", data=start)
        store.set_labels(child, _codex_subagent_labels_from_body("thread", event))
    if kind == "claude terminals":
        for each in (root, child):
            store.set_labels(each, {WRAPPER_LABEL_KEY: CLAUDE_NATIVE_WRAPPER_VALUE})
    store.set_labels(root, {STALE_RUNNER_LABEL: "runner-1"})
    store.set_session_live_status(root, root_status)
    store.set_session_live_status(child, "idle")
    _session_status_cache.pop(root, None)
    received: list[tuple[str, str, str]] = []  # runner, what it got, for which session
    recovery_turn_suppressed: list[bool] = []  # by each set-up of the root

    def client(runner_id: str | None) -> httpx.AsyncClient | None:
        if runner_id is None or (runner_id == "runner-1" and ended_runners):
            return None

        def receive(request: httpx.Request) -> httpx.Response:
            path = request.url.path
            if request.method == "POST" and path == "/v1/sessions":
                body = json.loads(request.content)
                received.append((runner_id, "set-up", body["session_id"]))
                if body["session_id"] == root:
                    envelope = body[SESSION_INIT_PAYLOAD_KEY]
                    recovery_turn_suppressed.append(envelope["suppress_recovery_turn"])
                    if kind == "set-up fails":
                        return httpx.Response(500)
                return httpx.Response(201, json={"session_id": body["session_id"]})
            if request.method == "POST" and path.endswith("/events"):
                received.append((runner_id, "message", path.split("/")[-2]))
            return httpx.Response(204)

        return httpx.AsyncClient(
            transport=httpx.MockTransport(receive), base_url="http://runner.example"
        )

    async def runner_client(
        session_id: str, _router: object, *, conversation: Any = None, **_options: object
    ) -> httpx.AsyncClient | None:
        return client((conversation or store.get_conversation(session_id)).runner_id)

    async def launch(conv: Any, *_args: object, **_options: object) -> Any:
        await asyncio.sleep(0.5)  # The second message arrives in this time.
        store.set_runner_id(conv.id, "runner-2")
        return SimpleNamespace(
            runner_id="runner-2", error=None, error_code=None, acknowledged=True
        )

    async def connected(session_id: str, *_args: object, **_options: object) -> Any:
        return await runner_client(session_id, None)

    monkeypatch.setattr(RunnerRouter, "runner_owner", lambda *_args: "root")
    monkeypatch.setattr(sessions_facade, "_get_runner_client", runner_client)
    monkeypatch.setattr(sessions_facade, "_launch_runner_on_host", launch)
    monkeypatch.setattr(sessions_facade, "_ensure_runner_relay_ready", AsyncMock())
    for module in (orchestration, routes_events):
        monkeypatch.setattr(module, "_wait_for_host_bound_runner_client", connected)
    monkeypatch.setattr(sessions_facade, "_wait_for_runner_client", connected)
    message = {
        "type": "message",
        "data": {"role": "user", "content": [{"type": "input_text", "text": "hello"}]},
    }
    async with _as(app, "root") as http:
        post = partial(http.post, f"/v1/sessions/{child}/events", json=message)
        answers = await asyncio.gather(post(), post())

    assert [answer.status_code for answer in answers] == [202, 202], answers[1].text
    rotated = root_status == "idle" and not in_the_roots_codex
    runner = "runner-2" if rotated else "runner-1"
    messaged = (runner, "message", root if in_the_roots_codex else child)
    assert [each for each in received if each[1] == "message"] == [messaged] * 2
    # Only a set-up session has an inbox, and the sub-agent's result needs its parent's.
    root_set_up = (runner, "set-up", root)
    root_set_ups = [each for each in received if each[1:] == ("set-up", root)]
    assert root_set_ups == ([root_set_up] if rotated else [])
    assert recovery_turn_suppressed == [True] * len(root_set_ups)
    if rotated:
        assert received[0] == root_set_up
        if kind == "claude terminals":
            # A terminal sub-agent is set up too: after its root, before its message.
            first_of_each = list(dict.fromkeys(received))
            assert first_of_each == [root_set_up, (runner, "set-up", child), messaged]
    assert ended_runners == ([root] if rotated else [])
    assert {store.get_conversation(each).runner_id for each in (root, child)} == {runner}
    # A root that keeps its runner keeps the mark for its next message.
    assert (STALE_RUNNER_LABEL in store.get_conversation(root).labels) is not rotated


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
