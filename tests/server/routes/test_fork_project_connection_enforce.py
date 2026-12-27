"""The server names the enforced connections of a session's project when the session starts."""

from __future__ import annotations

import dataclasses
from typing import Any

import pytest
from fastapi import FastAPI

from omnigent._fork import project_connection_enforce, project_connection_launch
from omnigent.managed_connections import ManagedConnections
from omnigent.project_connections import ENFORCED_FAMILIES_LABEL_KEY
from omnigent.runner.session_init_protocol import build_runner_session_init_payload
from omnigent.server import runner_session_init, session_instructions
from omnigent.server.routes._sessions import helpers, orchestration
from omnigent.server.routes.sessions import routes_core
from omnigent.stores.permission_store.sqlalchemy_store import SqlAlchemyPermissionStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.server.routes.test_managed_connections_api import app_and_service  # noqa: F401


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


def test_every_sender_of_a_session_init_uses_the_wrapped_builder() -> None:
    wrapped = session_instructions.session_init_payload_with_window
    assert hasattr(wrapped, "__fork_original__")
    for module in (orchestration, routes_core, helpers, runner_session_init):
        assert module.session_init_payload_with_window is wrapped
