"""Project and session writes keep their order of checks, reads, writes and sweeps."""

from __future__ import annotations

import functools
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from omnigent._fork import project_connection_move, project_connection_routes
from omnigent.server.routes import projects
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests._helpers.session import post_session_bundle
from tests.server.routes.test_project_connections_gates import (  # noqa: F401
    AGENT_ID,
    CODEX_NATIVE_BUNDLE,
    CODEX_PROJECT,
    ROUTING_LABEL,
    host_project,
    make_client,
)

ON = "project_connections"
MANAGED = {"connections": {"codex": {"source": "managed", "connection_id": "c" * 32}}}
_Build = Callable[[str, bool], httpx.AsyncClient]


@pytest.fixture()
def calls(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The names of the checks, reads, writes and sweeps a request runs, in order."""
    made: list[str] = []

    def record(owner: Any, name: str, label: str) -> None:
        original = getattr(owner, name)

        @functools.wraps(original)
        def recorder(*args: Any, **kwargs: Any) -> Any:
            made.append(label)
            return original(*args, **kwargs)

        monkeypatch.setattr(owner, name, recorder)

    async def swept(change: Any, **_kwargs: Any) -> None:
        made.append(change.name)

    def rebound(*_args: Any, **kwargs: Any) -> None:
        made.append(f"rebind:{(kwargs['new_project_id'] or '-')[0]}")

    record(projects, "require_user", "user")
    record(projects, "require_named_source_private", "private")
    record(projects, "announce_projects_changed", "announce")
    for name in ("create", "get", "update", "delete"):
        record(SqlAlchemyProjectStore, name, name)
    record(project_connection_routes, "_require_bindable", "bindable")
    monkeypatch.setattr(project_connection_routes, "apply_connection_change", swept)
    record(project_connection_move, "refuse_move_into_enforcing_project", "refuse")
    record(SqlAlchemyConversationStore, "set_conversation_project", "file")
    monkeypatch.setattr(project_connection_move, "rebind_session_project", rebound)
    return made


@pytest.mark.parametrize(
    ("features", "method", "body", "status", "expected"),
    [
        (ON, "POST", {"config": CODEX_PROJECT}, 200, "bindable create announce"),
        (ON, "POST", {"config": host_project()}, 400, ""),
        (ON, "POST", {"config": MANAGED}, 400, "bindable"),
        ("", "POST", {"config": MANAGED}, 200, "create announce"),
        (ON, "PATCH", {"config": {"icon": "x"}}, 200, "get get update announce"),
        (
            ON,
            "PATCH",
            {"config": {"connections": None}},
            200,
            "get get update announce UNBOUND",
        ),
        (
            ON,
            "PATCH",
            {"config": CODEX_PROJECT},
            200,
            "get bindable get update announce REPLACED",
        ),
        (ON, "PATCH", {"name": "renamed"}, 200, "get update announce"),
        ("", "PATCH", {"config": {"connections": None}}, 200, "update announce"),
        ("", "PATCH", {"name": "renamed"}, 200, "update announce"),
        # The delete route reads the project once for Factory, then once for its connections.
        (ON, "DELETE", None, 200, "get get delete PROJECT_DELETED announce"),
        ("", "DELETE", None, 200, "get delete announce"),
    ],
)
async def test_project_writes_keep_their_order(
    make_client: _Build,  # noqa: F811
    db_uri: str,
    calls: list[str],
    features: str,
    method: str,
    body: dict[str, Any] | None,
    status: int,
    expected: str,
) -> None:
    store = SqlAlchemyProjectStore(db_uri)
    path = "/v1/projects"
    if method == "POST":
        body = {"name": "new", **(body or {})}
    else:
        # Stored directly: the create route only accepts connections that exist.
        path += f"/{store.create('d' * 32, 'p', None, MANAGED).id}"
    async with make_client(features, False) as client:
        # The connection CODEX_PROJECT binds is the only one that exists.
        existing = CODEX_PROJECT["connections"]["codex"]["connection_id"]
        client._transport.app.state.managed_connections_store = SimpleNamespace(  # type: ignore[attr-defined]
            get=lambda cid, user_id: (
                SimpleNamespace(harnesses=("codex",)) if cid == existing else None
            )
        )
        calls.clear()
        response = await client.request(method, path, json=body)
    assert response.status_code == status, response.text
    assert calls == ["user", "private", *expected.split()]


@pytest.mark.parametrize("features", [ON, ""])
@pytest.mark.parametrize("method", ["PATCH", "DELETE"])
async def test_a_missing_project_is_not_found_and_sweeps_nothing(
    make_client: _Build,  # noqa: F811
    calls: list[str],
    features: str,
    method: str,
) -> None:
    async with make_client(features, False) as client:
        response = await client.request(
            method, f"/v1/projects/{'d' * 32}", json={"name": "x"} if method == "PATCH" else None
        )
    assert response.status_code == 404, response.text
    assert calls[-1] == ("update" if method == "PATCH" else "delete")


@pytest.mark.parametrize(
    ("features", "label", "filed", "target", "status", "expected"),
    [
        (ON, None, False, "project", 400, "get refuse"),
        (ON, "codex+isolated", False, "project", 200, "get refuse file rebind:d"),
        (ON, None, True, "", 200, "file rebind:-"),
        (ON, None, False, "missing", 404, "get"),
        ("", None, False, "project", 200, "get file"),
        ("", None, True, "", 200, "file"),
    ],
)
async def test_a_session_move_keeps_its_order(
    make_client: _Build,  # noqa: F811
    db_uri: str,
    calls: list[str],
    features: str,
    label: str | None,
    filed: bool,
    target: str,
    status: int,
    expected: str,
) -> None:
    conversations = SqlAlchemyConversationStore(db_uri)
    project = SqlAlchemyProjectStore(db_uri).create("d" * 32, "p", None, CODEX_PROJECT)
    async with make_client(features, False) as client:
        session = conversations.create_conversation(
            agent_id=AGENT_ID,
            labels={ROUTING_LABEL: label} if label else {},
            project_id=project.id if filed else None,
        )
        calls.clear()
        moved = await client.patch(
            f"/v1/sessions/{session.id}",
            json={"project_id": project.id if target == "project" else target},
        )
    assert moved.status_code == status, moved.text
    steps, trailing = calls[: len(expected.split())], calls[len(expected.split()) :]
    assert steps == expected.split()
    # Reads after the write build the response.
    assert set(trailing) <= {"get"}
    stored = conversations.get_conversation(session.id)
    assert stored is not None
    assert stored.project_id == (project.id if status == 200 and target else None)


@pytest.mark.parametrize(
    ("features", "launch_args", "args", "routed"),
    [
        (ON, None, None, True),
        (ON, ["--search"], ["--search"], True),
        ("", None, None, False),
        ("", ["--search"], ["--search"], False),
    ],
)
async def test_a_fork_takes_its_projects_connection(
    make_client: _Build,  # noqa: F811
    db_uri: str,
    features: str,
    launch_args: list[str] | None,
    args: list[str] | None,
    routed: bool,
) -> None:
    conversations = SqlAlchemyConversationStore(db_uri)
    async with make_client(features, False) as client:
        uploaded = await post_session_bundle(
            client.post, "/v1/sessions", CODEX_NATIVE_BUNDLE, metadata={}
        )
        assert uploaded.status_code == 201, uploaded.text
        source = uploaded.json()["session_id"]
        project = SqlAlchemyProjectStore(db_uri).create("d" * 32, "p", None, CODEX_PROJECT)
        # Filed in the store, so the source itself stays unrouted.
        conversations.set_conversation_project(source, project.id)
        body = {} if launch_args is None else {"terminal_launch_args": launch_args}
        forked = await client.post(f"/v1/sessions/{source}/fork", json=body)
    assert forked.status_code == 201, forked.text
    fork = conversations.get_conversation(forked.json()["id"])
    assert fork is not None
    assert sorted(fork.terminal_launch_args or []) == sorted(args or [])
    assert (ROUTING_LABEL in fork.labels) is routed


@pytest.mark.parametrize("bound", [True, False])
async def test_a_fork_of_a_session_on_the_hosts_configuration_drops_its_profile(
    make_client: _Build,  # noqa: F811
    db_uri: str,
    bound: bool,
) -> None:
    conversations = SqlAlchemyConversationStore(db_uri)
    async with make_client(ON, False) as client:
        uploaded = await post_session_bundle(
            client.post, "/v1/sessions", CODEX_NATIVE_BUNDLE, metadata={}
        )
        assert uploaded.status_code == 201, uploaded.text
        source = uploaded.json()["session_id"]
        config = CODEX_PROJECT if bound else {}
        project = SqlAlchemyProjectStore(db_uri).create("d" * 32, "p", None, config)
        conversations.set_conversation_project(source, project.id)
        conversations.set_labels(source, {ROUTING_LABEL: "codex+isolated"})
        stored = ["--search", "--profile", "team-a"]
        conversations.update_conversation(source, terminal_launch_args=stored)
        forked = await client.post(f"/v1/sessions/{source}/fork", json={})
    assert forked.status_code == 201, forked.text
    fork = conversations.get_conversation(forked.json()["id"])
    assert fork is not None
    assert fork.terminal_launch_args == ["--search"]
    assert (ROUTING_LABEL in fork.labels) is bound
    unchanged = conversations.get_conversation(source)
    assert unchanged is not None and unchanged.terminal_launch_args == stored
