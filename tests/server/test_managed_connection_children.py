"""Child sessions, filed in no project, use the project of the session that started them."""

import logging
from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi import Request

from omnigent._fork import project_connection_create
from omnigent.project_connection_models import narrow_model_options_for_project
from omnigent.project_connections import (
    MANAGED_CONNECTION_LABEL_KEY,
    PROJECT_CONNECTION_LABEL_KEY,
    PROJECT_CONNECTION_NOTE_LABEL_KEY,
    apply_project_connection_at_create,
    session_project_id,
)
from omnigent.server.connection_session_sweep import ConnectionChange, apply_connection_change
from omnigent.server.feature_flags import resolve_feature_flags
from omnigent.server.schemas import SessionCreateMetadata
from tests.server.test_managed_connection_broker import (
    BODY,
    H1,
    H2,
    LEVEL_OWNER,
    World,
    _binding,
)


@pytest.mark.parametrize(
    ("parent_owner", "parent_host", "filed", "allowed"),
    [
        ("owner", H1, False, True),
        ("other", H1, False, False),
        ("owner", H2, False, False),
        ("owner", H1, True, False),
    ],
)
async def test_child_project_binding(
    runtime_init: None,
    db_uri: str,
    parent_owner: str,
    parent_host: str,
    filed: bool,
    allowed: bool,
) -> None:
    world = World(db_uri)
    connection = world.service.create(BODY, user_id="owner", allow_shared=False)
    project = world.project("owner", _binding(connection.id))
    parent = world.session(parent_owner, parent_host, project)
    child = world.sessions.create_conversation(
        host_id=H1,
        workspace="/work",
        parent_conversation_id=parent,
        project_id=world.project("owner") if filed else None,
        labels={
            PROJECT_CONNECTION_LABEL_KEY: "claude+isolated",
            MANAGED_CONNECTION_LABEL_KEY: connection.id,
        },
    )
    world.permissions.grant("owner", child.id, LEVEL_OWNER)
    assert (await world.ask("owner", connection.id, child.id) is not None) is allowed


def _child(world: World, parent: str, connection_id: str, owner: str = "owner") -> str:
    """A sub-agent as the server creates it: no project and no host of its own."""
    world.permissions.ensure_user(owner)
    child = world.sessions.create_conversation(
        kind="sub_agent",
        parent_conversation_id=parent,
        labels={
            PROJECT_CONNECTION_LABEL_KEY: "claude+isolated",
            MANAGED_CONNECTION_LABEL_KEY: connection_id,
        },
    )
    world.permissions.grant(owner, child.id, LEVEL_OWNER)
    return child.id


def _family(db_uri: str, *, enforce: bool = True) -> tuple[World, str, str, list[str]]:
    """A project's session, its sub-agent and that one's sub-agent."""
    world = World(db_uri)
    body = {**BODY, "backend": "litellm", "models": [{"id": "claude-saved"}]}
    cid = world.service.create(body, user_id="owner", allow_shared=False).id
    binding = {"source": "managed", "connection_id": cid, "enforce": enforce}
    project = world.project("owner", {"connections": {"claude": binding}})
    parent = world.session("owner", H1, project)
    world.sessions.set_labels(parent, {MANAGED_CONNECTION_LABEL_KEY: cid})
    child = _child(world, parent, cid)
    return world, cid, project, [parent, child, _child(world, child, cid)]


@pytest.mark.parametrize("depth", [1, 2])
async def test_a_child_without_a_host_gets_its_ancestors_connection(
    runtime_init: None, db_uri: str, depth: int
) -> None:
    world, cid, project, sessions = _family(db_uri)
    world.service.attribution_headers_enabled = True
    payload = await world.ask("owner", cid, sessions[depth])
    assert payload is not None
    assert payload["headers"]["x-litellm-tags"] == f"omnigent-project:{project}"
    # Only on the host that runs the parent.
    assert await world.ask("owner", cid, sessions[depth], host_id=H2) is None


def test_a_parent_of_another_owner_lends_no_project(runtime_init: None, db_uri: str) -> None:
    world, cid, project, sessions = _family(db_uri)
    foreign = _child(world, sessions[0], cid, owner="other")
    for session_id, expected in ((sessions[2], project), (foreign, None)):
        conv = world.sessions.get_conversation(session_id)
        assert session_project_id(world.sessions, conv) == expected


def _request(world: World) -> Request:
    state = SimpleNamespace(
        feature_flags=resolve_feature_flags({"OMNIGENT_FEATURES": "project_connections"}),
        project_store=world.projects,
        permission_store=world.permissions,
        conversation_store=world.sessions,
        managed_connections_store=world.service,
    )
    return cast(Request, SimpleNamespace(app=SimpleNamespace(state=state)))


async def test_a_grandchild_is_routed_by_the_project_above_it(
    runtime_init: None, db_uri: str
) -> None:
    world, cid, _project, sessions = _family(db_uri)
    labels = await apply_project_connection_at_create(
        request=_request(world),
        project_id=None,
        project_store=world.projects,
        user_id="owner",
        parent_session_id=sessions[1],
        sub_spec=None,
        own_spec=None,
        agent=cast(Any, SimpleNamespace(bundle_location=None)),
        agent_cache=None,
        selected_harness="claude-native",
        validated_launch_args=None,
        logger=logging.getLogger(__name__),
    )
    assert labels[MANAGED_CONNECTION_LABEL_KEY] == cid


def test_an_uploaded_grandchild_is_routed_by_the_project_above_it(
    runtime_init: None, db_uri: str
) -> None:
    world, cid, _project, sessions = _family(db_uri)
    persisted: list[SessionCreateMetadata] = []
    persist = project_connection_create.wrap_persist_uploaded_agent(
        lambda _store, metadata: persisted.append(metadata), None
    )
    token = project_connection_create._UPLOAD_CONNECTION.set(
        project_connection_create.UploadConnection(
            app_state=_request(world).app.state,
            user_id="owner",
            project_id=None,
            parent_project_id=None,
            is_child=True,
            harness="claude-native",
            executor_auth=None,
        )
    )
    try:
        persist(world.sessions, SessionCreateMetadata(parent_session_id=sessions[1]))
    finally:
        project_connection_create._UPLOAD_CONNECTION.reset(token)
    assert persisted[0].labels[MANAGED_CONNECTION_LABEL_KEY] == cid


async def test_a_childs_picker_offers_its_projects_models(runtime_init: None, db_uri: str) -> None:
    world, _cid, _project, sessions = _family(db_uri)
    conv = world.sessions.get_conversation(sessions[2])
    rows = await narrow_model_options_for_project(
        _request(world), conv, "owner", "claude-native", [{"id": "host-model"}]
    )
    assert [row["id"] for row in rows] == ["claude-saved"]


@pytest.mark.parametrize(
    ("change", "enforce", "filtered"),
    [(ConnectionChange.UNBOUND, False, True), (ConnectionChange.DELETED, False, False)],
)
async def test_a_connection_change_reaches_the_children(
    runtime_init: None,
    db_uri: str,
    change: ConnectionChange,
    enforce: bool,
    filtered: bool,
) -> None:
    world, cid, project, sessions = _family(db_uri, enforce=enforce)
    result = await apply_connection_change(
        change,
        conversation_store=world.sessions,
        project_store=world.projects,
        host_registry=None,
        connection_id=cid,
        project_id=project if filtered else None,
    )
    assert result.affected == len(sessions)
    for session_id in sessions:
        # Not enforced, so each runs on without the connection instead of being stopped.
        conv = world.sessions.get_conversation(session_id)
        assert conv is not None and set(conv.labels) == {PROJECT_CONNECTION_NOTE_LABEL_KEY}
