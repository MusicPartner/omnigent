"""Child sessions, filed in no project, use the project of the session that started them."""

import logging
from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi import Request

from omnigent._fork import (
    project_connection_create,
    project_connection_enforce,
    project_connection_launch,
)
from omnigent._fork.project_connection_children import route_existing_children
from omnigent._fork.project_connection_fork import connect_fork
from omnigent._wrapper_labels import WRAPPER_LABEL_KEY
from omnigent.project_connection_models import narrow_model_options_for_project
from omnigent.project_connections import (
    ENFORCED_FAMILIES_LABEL_KEY,
    MANAGED_CONNECTION_LABEL_KEY,
    PROJECT_CONNECTION_LABEL_KEY,
    PROJECT_CONNECTION_NOTE_LABEL_KEY,
    ProjectConnectionError,
    apply_project_connection_at_create,
    connection_owner,
    is_routed_for,
    session_project_id,
)
from omnigent.runner.session_init_protocol import build_runner_session_init_payload
from omnigent.server import session_instructions
from omnigent.server.connection_session_sweep import ConnectionChange, apply_connection_change
from omnigent.server.feature_flags import resolve_feature_flags
from omnigent.server.routes.sessions import routes_events
from omnigent.server.schemas import SessionCreateMetadata, SessionEventInput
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
    return cast(Request, SimpleNamespace(headers={}, app=SimpleNamespace(state=state)))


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


CLAUDE_CHILD = (
    "claude",
    "_persist_external_subagent_start",
    {"subagent_id": "a5c7eff", "agent_type": "Explore", "description": "look"},
)
CODEX_CHILD = ("codex", "_persist_external_codex_subagent_start", {"thread_id": "thread_1"})
STARTS = {
    "claude": CLAUDE_CHILD,
    "codex": CODEX_CHILD,
    "codex-side-chat": (*CODEX_CHILD[:2], {"thread_id": "t", "agent_nickname": "Side chat"}),
    "copilot-or-acp": (
        "copilot",
        "_persist_external_acp_subagent_start",
        {"subagent_id": "s1", "title": "explore"},
    ),
}


@pytest.fixture
def connections_on(monkeypatch: pytest.MonkeyPatch, runtime_init: None) -> None:
    monkeypatch.setattr(project_connection_launch, "_server_enabled", True)


def _running(
    db_uri: str, family: str = "claude", *, routed: bool = True, enforce: bool = True
) -> tuple[World, str, str]:
    """A running session of a project that binds a connection for *family*."""
    world = World(db_uri)
    cid = world.service.create(BODY, user_id="owner", allow_shared=False).id
    binding = {"source": "managed", "connection_id": cid, "enforce": enforce}
    labels = {
        PROJECT_CONNECTION_LABEL_KEY: f"{family}+isolated",
        MANAGED_CONNECTION_LABEL_KEY: cid,
    }
    world.hosts.upsert_on_connect(H1, "host", "owner")
    parent = world.sessions.create_conversation(
        agent_id="c" * 32,
        runner_id="runner_1",
        host_id=H1,
        workspace="/work",
        project_id=world.project("owner", {"connections": {family: binding}}),
        labels=labels if routed else {},
    )
    world.permissions.grant("owner", parent.id, LEVEL_OWNER)
    return world, cid, parent.id


async def _mirror(world: World, parent_id: str, start: tuple[str, str, dict[str, str]]) -> str:
    """The child row the server makes when a harness reports a sub-agent of its own."""
    _, persist, data = start
    options = {"allow_side_chat": True} if "codex" in persist else {}
    child_id: str = await getattr(routes_events, persist)(
        parent_id,
        world.sessions.get_conversation(parent_id),
        SessionEventInput(type="external_subagent_start", data=data),
        world.sessions,
        **options,
    )
    return child_id


@pytest.mark.parametrize("name", STARTS)
async def test_a_sub_agent_of_the_harness_uses_the_connection_of_its_session(
    name: str, connections_on: None, db_uri: str
) -> None:
    family = STARTS[name][0]
    world, cid, parent = _running(db_uri, family)

    child = await _mirror(world, parent, STARTS[name])

    conv = world.sessions.get_conversation(child)
    assert conv is not None and is_routed_for(family, conv.labels)
    assert await world.ask("owner", cid, child) is not None
    assert await world.ask("owner", cid, child, host_id=H2) is None

    # A child can run its own harness, whose sub-agents are one level further down.
    nested = await _mirror(world, child, STARTS[name])
    assert await world.ask("owner", cid, nested) is not None


@pytest.mark.parametrize("enabled", [True, False])
async def test_a_sub_agent_of_a_session_without_the_connection_gets_none(
    enabled: bool, connections_on: None, db_uri: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(project_connection_launch, "_server_enabled", enabled)
    world, cid, parent = _running(db_uri, routed=not enabled)
    child = await _mirror(world, parent, CLAUDE_CHILD)
    route_existing_children(world.sessions)
    conv = world.sessions.get_conversation(child)
    assert conv is not None and (enabled is False or not is_routed_for("claude", conv.labels))
    assert enabled is False or await world.ask("owner", cid, child) is None


async def test_sub_agents_that_exist_already_take_over_the_connection(
    connections_on: None, db_uri: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    world, cid, parent = _running(db_uri)
    with monkeypatch.context() as before:
        before.setattr(project_connection_launch, "_server_enabled", False)
        child = await _mirror(world, parent, CLAUDE_CHILD)
        nested = await _mirror(world, child, CLAUDE_CHILD)
    # Not a part of the session's own harness: it may run another one, on the host's login.
    other = world.sessions.create_conversation(kind="sub_agent", parent_conversation_id=parent)

    route_existing_children(world.sessions)

    for session_id in (child, nested):
        assert await world.ask("owner", cid, session_id) is not None
    unchanged = world.sessions.get_conversation(other.id)
    assert unchanged is not None and unchanged.labels == {}


@pytest.mark.parametrize("restarted", [False, True])
@pytest.mark.parametrize(
    ("enforce", "user", "refused"),
    [(True, "owner", True), (False, "owner", False), (True, "viewer", False)],
)
async def test_a_fork_of_a_sub_agent_cannot_leave_an_enforced_connection(
    connections_on: None, db_uri: str, enforce: bool, user: str, refused: bool, restarted: bool
) -> None:
    """The fork is filed in no project, where nothing would keep it on the connection."""
    world, _, parent = _running(db_uri, enforce=enforce)
    source = world.sessions.get_conversation(await _mirror(world, parent, CLAUDE_CHILD))
    if restarted:
        world.sessions.replace_runner_id(parent, "runner_2")
    labels: dict[str, str] = {}

    async def fork() -> tuple[frozenset[str], list[str] | None, bool]:
        return await connect_fork(
            request=_request(world),
            project_store=world.projects,
            project_id=None,
            user_id=user,
            source=source,
            switching_agent=False,
            base_agent=SimpleNamespace(id="agent", bundle_location=None),
            agent_cache=None,
            continuation_harness="claude-native",
            copy_model_settings=True,
            launch_args=(None, False),
            dropped_label_keys=frozenset(),
            extra_labels=labels,
        )

    if refused:
        with pytest.raises(ProjectConnectionError, match="main session"):
            await fork()
        return
    dropped, _, _ = await fork()
    assert {PROJECT_CONNECTION_LABEL_KEY, MANAGED_CONNECTION_LABEL_KEY} <= dropped
    assert labels == {}


@pytest.mark.parametrize("restarted", [False, True])
@pytest.mark.parametrize("change", ["deleted", "unbound", "swapped", "key"])
async def test_a_connection_change_reaches_the_sub_agents_of_the_harness(
    connections_on: None, db_uri: str, change: str, restarted: bool
) -> None:
    """Also after a restart: the session has a new runner, its sub-agents keep the old one."""
    world, cid, parent = _running(db_uri, enforce=False)
    child = await _mirror(world, parent, CLAUDE_CHILD)
    nested = await _mirror(world, child, CLAUDE_CHILD)
    if restarted:
        world.sessions.replace_runner_id(parent, "runner_2")
    session = world.sessions.get_conversation(parent)
    assert session is not None and session.project_id is not None
    expected = None
    if change == "swapped":
        body = {**BODY, "name": "Team B"}
        expected = world.service.create(body, user_id="owner", allow_shared=False).id
        config = _binding(expected)
        world.projects.update(session.project_id, user_id="owner", config=config)
    elif change == "key":
        expected = cid

    result = await apply_connection_change(
        {
            "deleted": ConnectionChange.DELETED,
            "unbound": ConnectionChange.UNBOUND,
            "swapped": ConnectionChange.REPLACED,
            "key": ConnectionChange.KEY_CHANGED,
        }[change],
        conversation_store=world.sessions,
        project_store=world.projects,
        host_registry=None,
        connection_id=cid,
        project_id=session.project_id if change in ("unbound", "swapped") else None,
    )

    for session_id in (parent, child, nested):
        conv = world.sessions.get_conversation(session_id)
        assert conv is not None
        assert conv.labels.get(MANAGED_CONNECTION_LABEL_KEY) == expected
        assert (PROJECT_CONNECTION_NOTE_LABEL_KEY in conv.labels) == (expected is None)
        if expected is not None:
            assert await world.ask("owner", expected, session_id) is not None
    # The sub-agents have finished: only the session itself still holds the old key.
    assert (result.affected, result.kept_running) == (1, 1)


async def test_a_sub_agent_at_work_counts_as_running_on_the_old_key(
    connections_on: None, db_uri: str
) -> None:
    world, cid, parent = _running(db_uri)
    world.sessions.set_session_live_status(await _mirror(world, parent, CLAUDE_CHILD), "running")
    result = await apply_connection_change(
        ConnectionChange.KEY_CHANGED,
        conversation_store=world.sessions,
        project_store=world.projects,
        host_registry=None,
        connection_id=cid,
    )
    assert (result.affected, result.kept_running) == (2, 2)


@pytest.mark.parametrize("routed", [True, False])
async def test_a_sub_agent_of_a_sub_agent_keeps_its_project_after_a_restart(
    routed: bool, connections_on: None, db_uri: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A message moves the one it is for to the new runner, not the sub-agent above it."""
    world, cid, parent = _running(db_uri, routed=routed)
    monkeypatch.setattr(project_connection_enforce, "_stores", (world.projects, world.sessions))
    nested = await _mirror(world, await _mirror(world, parent, CLAUDE_CHILD), CLAUDE_CHILD)
    world.sessions.replace_runner_id(parent, "runner_2")
    conv = world.sessions.replace_runner_id(nested, "runner_2")

    assert is_routed_for("claude", conv.labels) is routed
    assert (await world.ask("owner", cid, nested) is not None) is routed
    payload = build_runner_session_init_payload(conv, server_version="test")
    body: Any = await session_instructions.session_init_payload_with_window(payload, conv)
    assert body["session_init"]["snapshot"]["labels"][ENFORCED_FAMILIES_LABEL_KEY] == "claude"


@pytest.mark.parametrize("owner", ["other", None])
async def test_a_row_that_only_looks_like_a_sub_agent_gets_nothing_from_its_parent(
    owner: str | None, connections_on: None, db_uri: str
) -> None:
    """A client can write the label that marks a sub-agent of the harness, and name a parent."""
    world, _, parent = _running(db_uri)
    mark = {WRAPPER_LABEL_KEY: "claude-code-native-ui-subagent"} if owner else {}
    false = world.sessions.create_conversation(
        kind="sub_agent", parent_conversation_id=parent, runner_id="runner_x", labels=mark
    )
    if owner is not None:
        world.permissions.ensure_user(owner)
        world.permissions.grant(owner, false.id, LEVEL_OWNER)

    route_existing_children(world.sessions)

    conv = world.sessions.get_conversation(false.id)
    assert conv is not None and conv.labels == mark
    assert connection_owner(world.sessions, conv) == owner
    assert session_project_id(world.sessions, conv) is None
