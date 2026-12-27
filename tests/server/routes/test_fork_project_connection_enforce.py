"""The server names the enforced connections of a session's project when the session starts."""

from __future__ import annotations

import dataclasses
import inspect
import json
import uuid
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from omnigent._fork import (
    project_connection_copilot,
    project_connection_enforce,
    project_connection_launch,
)
from omnigent.managed_connections import ManagedConnections
from omnigent.project_connections import (
    ENFORCED_FAMILIES_LABEL_KEY,
    ENFORCED_FAMILIES_UNREAD,
    MANAGED_CONNECTION_LABEL_KEY,
    PROJECT_CONNECTION_LABEL_KEY,
    ProjectConnectionError,
)
from omnigent.runner.session_init_protocol import build_runner_session_init_payload
from omnigent.server import runner_session_init, session_instructions
from omnigent.server.routes._sessions import helpers, orchestration
from omnigent.server.routes.sessions import routes_core, routes_events
from omnigent.server.schemas import SessionEventInput
from omnigent.stores.agent_store.sqlalchemy_store import SqlAlchemyAgentStore
from omnigent.stores.permission_store.sqlalchemy_store import SqlAlchemyPermissionStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.server.routes.test_managed_connections_api import _as, app_and_service  # noqa: F401


@pytest.fixture(autouse=True)
def _server_state(monkeypatch: pytest.MonkeyPatch) -> None:
    """Undo what the app of the test records for the server process."""
    monkeypatch.setattr(project_connection_launch, "_server_enabled", None)
    monkeypatch.setattr(project_connection_enforce, "_stores", None)


def _binding(enforce: bool) -> dict[str, Any]:
    return {"source": "managed", "connection_id": "0" * 32, "enforce": enforce}


async def _labels_sent(conversation: Any) -> dict[str, str]:
    payload = build_runner_session_init_payload(conversation, server_version="test")
    body: Any = await session_instructions.session_init_payload_with_window(payload, conversation)
    return body["session_init"]["snapshot"]["labels"]


async def test_the_envelope_names_the_families_the_project_enforces_now(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, service = app_and_service
    store = service.session_store
    assert store is not None
    projects = SqlAlchemyProjectStore(db_uri)
    bound = {"claude": _binding(True), "codex": _binding(True), "copilot": _binding(False)}
    project = projects.create("0" * 32, "p", user_id="alice", config={"connections": bound})

    def session(owner: str | None, **fields: Any) -> Any:
        created = store.create_conversation(labels={"team": "a"}, **fields)
        if owner is not None:
            SqlAlchemyPermissionStore(db_uri).grant(owner, created.id, 4)
        # Agent rows do not matter here; the envelope only needs an id.
        return dataclasses.replace(created, agent_id="agent")

    filed = session("alice", project_id=project.id)
    child = session("alice", parent_conversation_id=filed.id)
    both = {"team": "a", ENFORCED_FAMILIES_LABEL_KEY: "claude,codex"}
    assert await _labels_sent(filed) == both
    assert await _labels_sent(child) == both
    assert await _labels_sent(session("alice")) == {"team": "a"}
    stored = store.get_conversation(filed.id)
    assert stored is not None and stored.labels == {"team": "a"}

    # A session of somebody else is not told what the project enforces.
    foreign = session("bob", project_id=project.id)
    assert (await _labels_sent(foreign))[ENFORCED_FAMILIES_LABEL_KEY] == ""

    relaxed = {"claude": _binding(False)}
    projects.update(project.id, user_id="alice", config={"connections": relaxed})
    assert (await _labels_sent(filed))[ENFORCED_FAMILIES_LABEL_KEY] == ""

    with monkeypatch.context() as broken:
        broken.setattr(service.project_store, "get", lambda *_a, **_k: 1 / 0)
        assert (await _labels_sent(filed))[ENFORCED_FAMILIES_LABEL_KEY] == "unknown"

    project_connection_launch.configure_server(False)
    assert await _labels_sent(filed) == {"team": "a"}


async def test_each_message_tells_the_runner_what_the_project_enforces_now(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, service = app_and_service
    store = service.session_store
    assert store is not None
    projects = SqlAlchemyProjectStore(db_uri)
    config = {"connections": {"claude": _binding(True)}}
    project = projects.create("0" * 32, "p", user_id="alice", config=config)
    routed = {MANAGED_CONNECTION_LABEL_KEY: "0" * 32, PROJECT_CONNECTION_LABEL_KEY: "claude"}

    def session(labels: dict[str, str] | None = None, **fields: Any) -> str:
        created = store.create_conversation(labels=labels or {}, **fields)
        SqlAlchemyPermissionStore(db_uri).grant("alice", created.id, 4)
        return created.id

    sent: list[dict[str, Any]] = []

    def take(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/events"):
            sent.append(json.loads(request.content))
        return httpx.Response(200, json={})

    async def told(session_id: str, *, by_client: bool = True) -> str | None:
        conversation = store.get_conversation(session_id)
        assert conversation is not None
        content = [{"type": "input_text", "text": "hello"}]
        data: dict[str, Any] = {"role": "user", "content": content}
        if by_client:  # its own word about the rule does not get through
            data[ENFORCED_FAMILIES_LABEL_KEY] = "codex"
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(take), base_url="http://runner.example.com"
        ) as runner:
            await orchestration._forward_event_to_runner(
                session_id,
                conversation,
                SessionEventInput(type="message", data=data),
                store,
                runner,
                user_authored=True,
                factory=None,
            )
        return sent[-1].get(ENFORCED_FAMILIES_LABEL_KEY)

    filed = session(project_id=project.id)
    child = session(parent_conversation_id=filed)
    assert [await told(filed), await told(child)] == ["claude", "claude"]
    for enforce, says in ((False, ""), (True, "claude")):
        config = {"connections": {"claude": _binding(enforce)}}
        projects.update(project.id, user_id="alice", config=config)
        assert [await told(filed), await told(child)] == [says, says]

    def unreadable(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("the store is not reachable")

    unfiled, connected = session(), session(routed, project_id=project.id)
    monkeypatch.setattr(service.session_store, "get_session_owner", unreadable)
    assert await told(filed) == ENFORCED_FAMILIES_UNREAD
    # Neither of these needs the stores.
    monkeypatch.setattr(project_connection_enforce, "_enforced_families", unreadable)
    assert [await told(unfiled), await told(connected)] == ["", ENFORCED_FAMILIES_UNREAD]
    monkeypatch.setattr(project_connection_launch, "_server_enabled", False)
    assert await told(filed, by_client=False) is None


async def test_a_person_with_whom_the_project_is_shared_starts_copilot_on_their_own_login(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each runner asks the server's real routes, signed in as the owner of its session."""
    app, service = app_and_service
    store = service.session_store
    assert store is not None
    projects = SqlAlchemyProjectStore(db_uri)
    config = {"connections": {"copilot": _binding(True)}}
    project = projects.create("0" * 32, "p", user_id="alice", config=config)
    shared_with = ["bob"]

    def shared_projects(user_id: str, _ids: list[str]) -> list[tuple[Any, int]]:
        return [(project, 2)] if user_id in shared_with else []

    sharing = SimpleNamespace(may_be_enabled=lambda: True, shared_projects=shared_projects)
    monkeypatch.setattr(app.state, "factory", sharing, raising=False)
    fetched: list[str] = []
    monkeypatch.setattr(
        project_connection_copilot,
        "fetch_managed_connection",
        lambda id_, **_: fetched.append(id_),
    )
    monkeypatch.setattr(project_connection_enforce, "_last_known", {})

    async def start(user: str, session_id: str, session: dict[str, Any] | None = None) -> Any:
        async with _as(app, user) as runner:
            if session is None:
                answer = await runner.get(f"/v1/sessions/{session_id}?include_items=false")
                assert answer.status_code == 200, answer.text
                session = answer.json()
            assert session is not None
            return await project_connection_copilot.native_copilot_route(
                session_id, runner, session
            )

    filed: dict[str, str] = {}
    for user in ("alice", "bob"):
        agent = SqlAlchemyAgentStore(db_uri).create(uuid.uuid4().hex, user, "bundle")
        created = store.create_conversation(agent_id=agent.id, project_id=project.id)
        SqlAlchemyPermissionStore(db_uri).grant(user, created.id, 4)
        filed[user] = created.id

    assert await start("bob", filed["bob"]) is None
    refused = "requires its Copilot connection"
    with pytest.raises(ProjectConnectionError, match=refused):
        await start("alice", filed["alice"])
    shared_with.clear()
    assert await start("bob", filed["bob"]) is None

    # The runner read the session just before the project was deleted.
    before = {"project_id": project.id, "labels": {}}
    assert projects.delete(project.id, user_id="alice")
    with pytest.raises(ProjectConnectionError, match=refused):
        await start("alice", filed["alice"], before)
    assert await start("alice", filed["alice"]) is None
    assert fetched == []


def test_a_skill_command_tells_the_rule_like_a_message() -> None:
    assert routes_events._dispatch_skill_slash_command_to_runner is (
        helpers._dispatch_skill_slash_command_to_runner
    )
    assert hasattr(helpers._dispatch_skill_slash_command_to_runner, "__fork_original__")


def test_the_senders_of_a_message_still_add_the_fields_that_carry_the_rule() -> None:
    """Without them the runner asks the server at every turn, which nobody would notice."""
    for sender in (
        orchestration._forward_event_to_runner,
        helpers._dispatch_skill_slash_command_to_runner,
    ):
        assert "**host_chrome_turn_flag()" in inspect.getsource(sender.__fork_original__)


def test_every_sender_of_a_session_init_uses_the_wrapped_builder() -> None:
    wrapped = session_instructions.session_init_payload_with_window
    assert hasattr(wrapped, "__fork_original__")
    for module in (orchestration, routes_core, helpers, runner_session_init):
        assert module.session_init_payload_with_window is wrapped
