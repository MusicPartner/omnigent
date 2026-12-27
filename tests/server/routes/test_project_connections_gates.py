"""The ``project_connections`` feature gates session creation and project rebinding."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from omnigent.db.utils import builtin_agent_id
from omnigent.native.bridge_labels import CODEX_NATIVE_BRIDGE_ID_LABEL_KEY
from omnigent.project_connections import MANAGED_CONNECTION_LABEL_KEY
from omnigent.runtime.agent_cache import AgentCache
from omnigent.server.app import create_app
from omnigent.server.feature_flags import resolve_feature_flags
from omnigent.stores.agent_store.sqlalchemy_store import SqlAlchemyAgentStore
from omnigent.stores.artifact_store.local import LocalArtifactStore
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.file_store.sqlalchemy_store import SqlAlchemyFileStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests._helpers.session import bundle_files, post_session_bundle

pytestmark = pytest.mark.asyncio

AGENT_NAME = "generic-builtin"
AGENT_ID = builtin_agent_id(AGENT_NAME)
ROUTING_LABEL = "omnigent.project_connection"
NOTE_LABEL = "omnigent.project_connection_note"
CID = "e" * 32
CODEX_PROJECT = {"connections": {"codex": {"source": "managed", "connection_id": CID}}}


def host_project(*, enforce: bool = True) -> dict[str, dict[str, dict[str, object]]]:
    """The config of a project saved before a connection had to be managed."""
    return {"connections": {"codex": {"codex_profile": "team-a", "enforce": enforce}}}


def _stored_project(db_uri: str, config: dict[str, dict[str, dict[str, object]]]) -> str:
    """A project written to the store: the create route only accepts connections that exist."""
    return SqlAlchemyProjectStore(db_uri).create("d" * 32, "p", None, config).id


@pytest.fixture()
def make_client(
    runtime_init: None, db_uri: str, tmp_path: Path
) -> Callable[[str, bool], httpx.AsyncClient]:
    def build(features: str, project_required: bool) -> httpx.AsyncClient:
        artifact_store = LocalArtifactStore(str(tmp_path / "artifacts"))
        agent_store = SqlAlchemyAgentStore(db_uri)
        agent_store.create(AGENT_ID, AGENT_NAME, f"{AGENT_ID}/bundle")
        app: FastAPI = create_app(
            agent_store=agent_store,
            file_store=SqlAlchemyFileStore(db_uri),
            conversation_store=SqlAlchemyConversationStore(db_uri),
            artifact_store=artifact_store,
            agent_cache=AgentCache(artifact_store=artifact_store, cache_dir=tmp_path / "cache"),
            project_store=SqlAlchemyProjectStore(db_uri),
            feature_flags=resolve_feature_flags({"OMNIGENT_FEATURES": features}),
            server_config={"project_required": project_required},
        )
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")

    return build


@pytest.mark.parametrize(
    ("features", "required", "status"),
    [
        ("project_connections", True, 400),
        ("project_connections", False, 201),
        # The config key does nothing while the feature is off.
        ("", True, 201),
    ],
)
async def test_project_required_applies_only_while_connections_are_on(
    make_client: Callable[[str, bool], httpx.AsyncClient],
    features: str,
    required: bool,
    status: int,
) -> None:
    async with make_client(features, required) as client:
        response = await client.post("/v1/sessions", json={"agent_id": AGENT_ID})
    assert response.status_code == status, response.text
    if status == 400:
        assert "requires a project" in response.text


@pytest.mark.parametrize(("features", "noted"), [("project_connections", True), ("", False)])
async def test_project_change_rebinds_a_routed_session_only_while_on(
    make_client: Callable[[str, bool], httpx.AsyncClient], db_uri: str, features: str, noted: bool
) -> None:
    async with make_client(features, False) as client:
        project_id = _stored_project(db_uri, CODEX_PROJECT)
        created = await client.post("/v1/sessions", json={"agent_id": AGENT_ID})
        assert created.status_code == 201, created.text
        session_id = created.json()["id"]
        # The server stamps the routing label at creation; seed it as it would.
        SqlAlchemyConversationStore(db_uri).set_labels(
            session_id, {ROUTING_LABEL: "codex+isolated"}
        )

        moved = await client.patch(f"/v1/sessions/{session_id}", json={"project_id": project_id})
        assert moved.status_code == 200, moved.text
        labels = (await client.get(f"/v1/sessions/{session_id}")).json()["labels"]

    assert (NOTE_LABEL in labels) is noted


async def test_moving_a_family_gives_every_member_the_new_projects_connection(
    make_client: Callable[[str, bool], httpx.AsyncClient], db_uri: str
) -> None:
    old, new = "a" * 32, "b" * 32
    # Stored directly: the create route only accepts connections that exist.
    targets = [
        SqlAlchemyProjectStore(db_uri).create(
            project_id,
            project_id[0],
            None,
            {"connections": {"codex": {"source": "managed", "connection_id": connection_id}}},
        )
        for project_id, connection_id in (("c" * 32, old), ("d" * 32, new))
    ]
    conversations = SqlAlchemyConversationStore(db_uri)
    async with make_client("project_connections", False) as client:
        first, second = (
            conversations.create_conversation(
                agent_id=AGENT_ID,
                project_id=targets[0].id,
                labels={ROUTING_LABEL: "codex+isolated", MANAGED_CONNECTION_LABEL_KEY: old},
            )
            for _ in range(2)
        )
        conversations.add_new_sibling(first.id, second.id, user_id=None)
        moved = await client.patch(f"/v1/sessions/{first.id}", json={"project_id": targets[1].id})
    assert moved.status_code == 200, moved.text
    family = conversations.get_session_family(first.id)
    assert [
        (member.project_id, member.labels[MANAGED_CONNECTION_LABEL_KEY]) for member in family
    ] == [(targets[1].id, new)] * 2


@pytest.mark.parametrize(
    ("features", "enforce", "status"),
    [("project_connections", True, 400), ("project_connections", False, 201), ("", True, 201)],
)
async def test_an_import_into_an_enforcing_project_is_refused_like_a_move(
    make_client: Callable[[str, bool], httpx.AsyncClient],
    db_uri: str,
    features: str,
    enforce: bool,
    status: int,
) -> None:
    connection = {**CODEX_PROJECT["connections"]["codex"], "enforce": enforce}
    async with make_client(features, False) as client:
        SqlAlchemyAgentStore(db_uri).create(
            builtin_agent_id("codex-native-ui"), "codex-native-ui", "builtin://codex-native-ui"
        )
        project_id = _stored_project(db_uri, {"connections": {"codex": connection}})
        item = {
            "type": "message",
            "response_id": "codex:turn-1",
            "data": {"role": "user", "content": [{"type": "input_text", "text": "hi"}]},
        }
        body = {"source": "codex", "external_session_id": "local-1", "items": [item]}
        imported = await client.post("/v1/imports", json={**body, "project_id": project_id})
    assert imported.status_code == status, imported.text
    stored = SqlAlchemyConversationStore(db_uri).find_conversation_by_external_session_id(
        "local-1"
    )
    assert (stored is None) is (status == 400)
    if status == 400:
        assert "project requires its model connection" in imported.text


CODEX_NATIVE_BUNDLE = bundle_files(
    {
        "config.yaml": (
            b"spec_version: 1\nname: worker\nprompt: work\n"
            b"executor:\n  type: omnigent\n  config:\n    harness: codex-native\n"
        )
    }
)


async def test_uploaded_agent_follows_the_project_connection(
    make_client: Callable[[str, bool], httpx.AsyncClient], db_uri: str
) -> None:
    async with make_client("project_connections", True) as client:
        refused = post_session_bundle(client.post, "/v1/sessions", CODEX_NATIVE_BUNDLE)
        filed = post_session_bundle(
            client.post,
            "/v1/sessions",
            CODEX_NATIVE_BUNDLE,
            metadata={"project_id": _stored_project(db_uri, CODEX_PROJECT)},
        )
        refused, filed = await refused, await filed
        assert refused.status_code == 400 and "requires a project" in refused.text
        assert filed.status_code == 201, filed.text
    conv = SqlAlchemyConversationStore(db_uri).get_conversation(filed.json()["session_id"])
    assert conv is not None
    assert conv.labels[ROUTING_LABEL] == "codex+isolated"
    assert conv.labels[MANAGED_CONNECTION_LABEL_KEY] == CID


@pytest.mark.parametrize("enforce", [True, False])
async def test_a_new_session_in_a_project_with_a_host_binding_is_refused_or_noted(
    make_client: Callable[[str, bool], httpx.AsyncClient], db_uri: str, enforce: bool
) -> None:
    async with make_client("project_connections", False) as client:
        created = await post_session_bundle(
            client.post,
            "/v1/sessions",
            CODEX_NATIVE_BUNDLE,
            metadata={"project_id": _stored_project(db_uri, host_project(enforce=enforce))},
        )
    assert "Choose a model connection" in created.text or not enforce
    if enforce:
        assert created.status_code == 400, created.text
        return
    assert created.status_code == 201, created.text
    conv = SqlAlchemyConversationStore(db_uri).get_conversation(created.json()["session_id"])
    assert conv is not None and ROUTING_LABEL not in conv.labels
    assert "the sign-in of its host" in conv.labels[NOTE_LABEL]


@pytest.mark.parametrize("label", [ROUTING_LABEL, NOTE_LABEL, "omnigent.managed_connection"])
async def test_clients_cannot_set_the_routing_labels(
    make_client: Callable[[str, bool], httpx.AsyncClient], label: str
) -> None:
    async with make_client("", False) as client:
        seeded = await client.post(
            "/v1/sessions", json={"agent_id": AGENT_ID, "labels": {label: "codex"}}
        )
        created = await client.post("/v1/sessions", json={"agent_id": AGENT_ID})
        patched = await client.patch(
            f"/v1/sessions/{created.json()['id']}", json={"labels": {label: "codex"}}
        )
    assert seeded.status_code == 400 and "server-owned" in seeded.text
    assert patched.status_code == 400 and "server-owned" in patched.text


async def test_a_native_clear_successor_takes_its_routing_from_the_project(
    make_client: Callable[[str, bool], httpx.AsyncClient],
) -> None:
    """``/clear`` copies every label of the old session, the server-owned ones included."""
    copied = {
        ROUTING_LABEL: "claude",
        MANAGED_CONNECTION_LABEL_KEY: "old",
        CODEX_NATIVE_BRIDGE_ID_LABEL_KEY: "b1",
    }
    async with make_client("project_connections", False) as client:
        successor = await client.post(
            "/v1/sessions", json={"agent_id": AGENT_ID, "labels": copied}
        )
    assert successor.status_code == 201, successor.text
    labels = successor.json()["labels"]
    assert labels[CODEX_NATIVE_BRIDGE_ID_LABEL_KEY] == "b1"
    assert not {ROUTING_LABEL, MANAGED_CONNECTION_LABEL_KEY} & labels.keys()


async def test_patch_with_the_feature_off_keeps_stored_connections(
    make_client: Callable[[str, bool], httpx.AsyncClient], db_uri: str
) -> None:
    """A config PATCH that omits connections keeps them when the feature is off; null clears."""
    async with make_client("", False) as client:
        created = await client.post(
            "/v1/projects", json={"name": "p", "config": {"host_id": "h", **CODEX_PROJECT}}
        )
        project_id = created.json()["id"]
        patched = await client.patch(f"/v1/projects/{project_id}", json={"config": {"icon": "x"}})
        assert patched.status_code == 200, patched.text
        stored = SqlAlchemyProjectStore(db_uri).get(project_id, user_id=None)
        assert stored is not None and stored.config["connections"] == CODEX_PROJECT["connections"]
        assert stored.config["icon"] == "x" and "host_id" not in stored.config

        cleared = await client.patch(
            f"/v1/projects/{project_id}", json={"config": {"connections": None}}
        )
        assert cleared.status_code == 200, cleared.text
    stored = SqlAlchemyProjectStore(db_uri).get(project_id, user_id=None)
    assert stored is not None and "connections" not in stored.config


async def test_the_keep_marker_covers_only_the_config_it_was_set_for(
    runtime_init: None, db_uri: str
) -> None:
    """A marker left in the request's context never keeps connections for another update."""
    from omnigent.project_connections import KEEP_STORED_CONNECTIONS

    store = SqlAlchemyProjectStore(db_uri)
    created = store.create("b" * 32, "p", None, config=dict(CODEX_PROJECT))
    patched = {"icon": "x"}
    token = KEEP_STORED_CONNECTIONS.set(patched)
    try:
        kept = store.update(created.id, user_id=None, config=patched)
        dropped = store.update(created.id, user_id=None, config={"icon": "y"})
    finally:
        KEEP_STORED_CONNECTIONS.reset(token)
    assert kept is not None and kept.config["connections"] == CODEX_PROJECT["connections"]
    assert dropped is not None and "connections" not in dropped.config
