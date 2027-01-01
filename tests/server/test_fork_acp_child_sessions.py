"""ACP agents that Omnigent writes can start child sessions, within their parent's rights."""

from __future__ import annotations

import inspect
import logging
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import yaml
from fastapi import FastAPI

from omnigent import cli
from omnigent._fork import patches
from omnigent._fork.acp_child_sessions import CAP_ACP_PLAN_APPROVALS, _allow_children
from omnigent._fork.copilot_started_modes import mode_labels
from omnigent.entities import Conversation
from omnigent.host.frames import HOST_CAPABILITIES, HostHelloFrame
from omnigent.mcp_selection import MCP_SELECTION_HEADER
from omnigent.runner.identity import OMNIGENT_INTERNAL_WS_ORIGIN
from omnigent.runtime.agent_cache import AgentCache
from omnigent.server import app as server_app
from omnigent.server.auth import LEVEL_EDIT, LEVEL_MANAGE, LEVEL_OWNER, LEVEL_READ
from omnigent.server.permissions import check_session_access
from omnigent.server.routes._sessions.helpers import _inherited_parent_permission_launch_args
from omnigent.spec import load
from omnigent.stores.agent_store.sqlalchemy_store import SqlAlchemyAgentStore
from omnigent.stores.artifact_store.local import LocalArtifactStore
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.permission_store.sqlalchemy_store import SqlAlchemyPermissionStore
from omnigent.tools.manager import ToolManager

patches.install()

CHILD_TOOLS = {
    "sys_session_create",
    "sys_session_send",
    "sys_session_close",
    "sys_list_models",
}
ACP_HARNESSES = ["acp:my-tool", "grok"]
OWNER = "alice@example.com"
READER = "bob@example.com"
STRANGER = "carol@example.com"


def _picker_name(harness: str) -> str:
    return harness.removeprefix("acp:")


def _offered_child_tools(source: Path | bytes, dest: Path) -> tuple[bool, set[str]]:
    spec = load(source, dest=dest)
    manager = ToolManager(spec, os_env_schema_only=True)
    try:
        return spec.spawn, CHILD_TOOLS & set(manager.get_tool_names())
    finally:
        manager.shutdown()


def _launcher_file(harness: str) -> Path:
    return cli._materialize_harness_launcher_file(harness=harness, model=None, system_prompt=None)


@pytest.mark.parametrize("harness", ACP_HARNESSES)
def test_a_picker_agent_can_start_child_sessions(harness: str, tmp_path: Path) -> None:
    bundle = server_app._build_acp_bundle(harness=harness, name=_picker_name(harness))

    assert _offered_child_tools(bundle, tmp_path / "bundle") == (True, CHILD_TOOLS)


@pytest.mark.parametrize(
    ("harness", "allowed"),
    [("acp:my-tool", True), ("grok", True), ("claude-sdk", False)],
)
def test_only_an_acp_launcher_file_gets_child_sessions(
    harness: str, allowed: bool, tmp_path: Path
) -> None:
    generated = _launcher_file(harness)

    assert _offered_child_tools(generated, tmp_path / "bundle") == (
        allowed,
        CHILD_TOOLS if allowed else set(),
    )
    assert ("spawn" in yaml.safe_load(generated.read_text(encoding="utf-8"))) is allowed


@pytest.mark.parametrize("harness", ACP_HARNESSES)
def test_a_picker_bundle_has_the_same_bytes_each_time(harness: str) -> None:
    name = _picker_name(harness)

    first = server_app._build_acp_bundle(harness=harness, name=name)

    assert server_app._build_acp_bundle(harness=harness, name=name) == first


@pytest.mark.parametrize("source", ["picker", "launcher", "authored"])
async def test_acp_spawn_follows_the_host_loading_the_bundle(
    source: str,
    app: FastAPI,
    client: httpx.AsyncClient,
    db_uri: str,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    harness = "acp:copilot-cli"
    if source == "picker":
        bundle = server_app._build_acp_bundle(harness=harness, name="copilot-cli")
    elif source == "launcher":
        bundle = cli._bundle(_launcher_file(harness))
    else:
        authored = tmp_path / "custom.yaml"
        authored.write_text(
            "name: custom\nprompt: Help.\nexecutor:\n  harness: acp:copilot-cli\nspawn: true\n",
            encoding="utf-8",
        )
        bundle = cli._bundle(authored)
    agent = app.state.agent_store.create("b" * 32, "example", "example.tar.gz")
    LocalArtifactStore(str(tmp_path / "artifacts")).put(agent.bundle_location, bundle)
    host_id = "a" * 32
    conversations = SqlAlchemyConversationStore(db_uri)
    session = conversations.create_conversation(
        agent_id=agent.id, host_id=host_id, workspace=str(tmp_path)
    )
    child = conversations.create_conversation(
        kind="sub_agent", agent_id=agent.id, parent_conversation_id=session.id
    )
    path = f"/v1/sessions/{session.id}/agent/contents"
    registry = app.state.host_registry
    older = [token for token in HOST_CAPABILITIES if token != CAP_ACP_PLAN_APPROVALS]
    runner = {MCP_SELECTION_HEADER: "1", "User-Agent": "omnigent-runner/test"}
    caplog.set_level(logging.INFO, logger="omnigent._fork.acp_child_sessions")
    for host, capabilities in [("unknown", None), ("current", HOST_CAPABILITIES), ("old", older)]:
        if capabilities is not None:
            registry.register(
                host_id=host_id,
                ws=SimpleNamespace(),
                hello=HostHelloFrame(
                    version="0.27.0",
                    frame_protocol_version=1,
                    name=host,
                    capabilities=capabilities,
                ),
                owner=None,
            )
        allowed = host == "current" or source == "authored"
        for reader, target, headers in [
            ("runner", session, runner),
            ("child", child, runner),
            ("skills", session, {"Origin": OMNIGENT_INTERNAL_WS_ORIGIN}),
        ]:
            caplog.clear()
            response = await client.get(
                f"/v1/sessions/{target.id}/agent/contents", headers=headers
            )
            response.raise_for_status()
            assert _offered_child_tools(response.content, tmp_path / host / reader) == (
                allowed,
                CHILD_TOOLS if allowed else set(),
            )
            assert caplog.text.count("ACP child sessions disabled") == int(not allowed)
    exported = await client.get(path, headers={"User-Agent": "omnigent-cli/test"})
    assert exported.content == bundle


@pytest.mark.parametrize(("written", "kept"), [(None, True), (True, True), (False, False)])
def test_the_wrapper_keeps_what_an_agent_file_says(
    written: bool | None, kept: bool, tmp_path: Path
) -> None:
    agent_file = tmp_path / "config.yaml"
    agent = {"name": "my-tool"} if written is None else {"name": "my-tool", "spawn": written}
    agent_file.write_text(yaml.safe_dump(agent), encoding="utf-8")

    _allow_children(agent_file)

    assert yaml.safe_load(agent_file.read_text(encoding="utf-8"))["spawn"] is kept


@pytest.mark.parametrize(
    ("file_name", "header"),
    [("config.yaml", {"spec_version": 1}), ("my-tool.yaml", {})],
)
def test_an_operator_written_acp_agent_keeps_spawn_off(
    file_name: str, header: dict[str, int], tmp_path: Path
) -> None:
    source = tmp_path / "agent"
    source.mkdir()
    executor = (
        {"type": "omnigent", "config": {"harness": "acp:my-tool"}}
        if header
        else {"harness": "acp:my-tool"}
    )
    agent = {**header, "name": "my-tool", "prompt": "Help.", "spawn": False, "executor": executor}
    (source / file_name).write_text(yaml.safe_dump(agent), encoding="utf-8")

    assert _offered_child_tools(source, tmp_path / "bundle") == (False, set())


@pytest.mark.parametrize("harness", ACP_HARNESSES)
def test_a_row_from_an_earlier_version_is_refreshed(
    harness: str, tmp_path: Path, db_uri: str
) -> None:
    name = _picker_name(harness)
    agent_store = SqlAlchemyAgentStore(db_uri)
    artifact_store = LocalArtifactStore(str(tmp_path / "artifacts"))
    agent_cache = AgentCache(artifact_store=artifact_store, cache_dir=tmp_path / "cache")

    def seed(bundle: bytes) -> tuple[str, str, bool]:
        server_app._ensure_builtin_agent(
            agent_store, artifact_store, agent_cache, name=name, bundle_bytes=bundle
        )
        row = agent_store.get_by_name(name)
        assert row is not None
        spec = agent_cache.load(row.id, row.bundle_location).spec
        return row.id, row.bundle_location, spec.spawn

    earlier_build = inspect.unwrap(server_app._build_acp_bundle)
    assert earlier_build is not server_app._build_acp_bundle

    old_id, old_location, old_spawn = seed(earlier_build(harness=harness, name=name))
    new_id, new_location, new_spawn = seed(
        server_app._build_acp_bundle(harness=harness, name=name)
    )

    assert (old_spawn, new_spawn) == (False, True)
    assert new_id == old_id
    assert new_location != old_location


@pytest.fixture()
def session_tree(db_uri: str) -> SimpleNamespace:
    """An ACP session with a child and a grandchild, owned by one user and read by another."""
    conversations = SqlAlchemyConversationStore(db_uri)
    permissions = SqlAlchemyPermissionStore(db_uri)
    parent = conversations.create_conversation(harness_override="acp:my-tool")
    child = conversations.create_conversation(
        kind="sub_agent", title="child", parent_conversation_id=parent.id
    )
    grandchild = conversations.create_conversation(
        kind="sub_agent", title="grandchild", parent_conversation_id=child.id
    )
    for user in (OWNER, READER, STRANGER):
        permissions.ensure_user(user)
    permissions.grant(OWNER, parent.id, LEVEL_OWNER)
    permissions.grant(READER, parent.id, LEVEL_READ)
    return SimpleNamespace(
        conversations=conversations,
        permissions=permissions,
        ids={"parent": parent.id, "child": child.id, "grandchild": grandchild.id},
    )


def _allowed_levels(tree: SimpleNamespace, user: str, session: str) -> set[int]:
    return {
        level
        for level in (LEVEL_READ, LEVEL_EDIT, LEVEL_MANAGE, LEVEL_OWNER)
        if check_session_access(
            user, tree.ids[session], level, tree.permissions, tree.conversations
        )
    }


@pytest.mark.parametrize("session", ["parent", "child", "grandchild"])
@pytest.mark.parametrize(
    ("user", "levels"),
    [
        (OWNER, {LEVEL_READ, LEVEL_EDIT, LEVEL_MANAGE, LEVEL_OWNER}),
        (READER, {LEVEL_READ}),
        (STRANGER, set()),
    ],
)
def test_rights_on_a_child_session_are_those_on_its_parent(
    session_tree: SimpleNamespace, session: str, user: str, levels: set[int]
) -> None:
    assert _allowed_levels(session_tree, user, session) == levels


@pytest.mark.parametrize("granted", ["child", "grandchild"])
def test_a_grant_on_a_child_session_alone_gives_nothing(
    session_tree: SimpleNamespace, granted: str
) -> None:
    session_tree.permissions.grant(STRANGER, session_tree.ids[granted], LEVEL_OWNER)

    for session in session_tree.ids:
        assert _allowed_levels(session_tree, STRANGER, session) == set(), session


def _parent(labels: dict[str, str]) -> Conversation:
    return Conversation(
        id="conv_parent",
        created_at=1,
        updated_at=1,
        root_conversation_id="conv_parent",
        labels=labels,
    )


@pytest.mark.parametrize("child", ["claude-native", "codex-native", "copilot-native"])
def test_a_child_does_not_inherit_allow_all_from_an_acp_parent(child: str) -> None:
    parent = _parent(mode_labels("acp:copilot-cli", "allow-all"))

    assert _inherited_parent_permission_launch_args(parent, child, None) is None
