"""Tests for the host-advertised ACP picker agents and the hidden headless Copilot row."""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from omnigent._fork.server_app import ForkServer
from omnigent.cli import _preregister_agent
from omnigent.db.utils import builtin_agent_id
from omnigent.onboarding.acp_auth import AcpAgentEntry
from omnigent.runtime.agent_cache import AgentCache
from omnigent.server import app as server_app
from omnigent.server import fork_picker_agents
from omnigent.server.auth import LEVEL_MANAGE, LEVEL_READ
from omnigent.server.seeded_agents import SEEDED_AGENTS_ENV
from omnigent.spec import extract_safe
from omnigent.stores.agent_store.sqlalchemy_store import SqlAlchemyAgentStore
from omnigent.stores.artifact_store.local import LocalArtifactStore
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.file_store.sqlalchemy_store import SqlAlchemyFileStore
from omnigent.stores.host_store import HostStore
from omnigent.stores.permission_store.sqlalchemy_store import SqlAlchemyPermissionStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from omnigent.stores.scheduled_task_store.sqlalchemy_store import (
    SqlAlchemyScheduledTaskStore,
)
from tests._helpers.statements import recorded_statements
from tests.server.integration.test_hosts_api import _HOST_ID, _connect_host
from tests.server.routes import test_factory_identity_sessions as sessions
from tests.server.routes.test_factory_identity_sessions import (  # noqa: F401
    _project_with_identity,
    client_for,
)
from tests.server.routes.test_factory_routes import _share


@pytest.fixture()
def stores(tmp_path: Path, db_uri: str) -> SimpleNamespace:
    artifact_store = LocalArtifactStore(str(tmp_path / "artifacts"))
    return SimpleNamespace(
        agent_store=SqlAlchemyAgentStore(db_uri),
        artifact_store=artifact_store,
        agent_cache=AgentCache(artifact_store=artifact_store, cache_dir=tmp_path / "cache"),
    )


def _seed(stores: SimpleNamespace) -> frozenset[str]:
    """Run the startup seeding and return the names it hides from New Chat."""
    return server_app._ensure_default_agents(
        stores.agent_store, stores.artifact_store, stores.agent_cache
    )


def _seed_old_copilot_row(stores: SimpleNamespace) -> str:
    """Add the headless Copilot built-in as an earlier version seeded it; return its id."""
    server_app._ensure_builtin_agent(
        stores.agent_store,
        stores.artifact_store,
        stores.agent_cache,
        name="copilot",
        bundle_bytes=server_app._build_acp_bundle(harness="copilot", name="copilot"),
    )
    return builtin_agent_id("copilot")


@pytest.fixture(autouse=True)
def only_harness_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    """No configured ACP agent, and none of the bundled agents, which are slow to seed."""
    monkeypatch.setattr("omnigent.onboarding.acp_auth.acp_agents", lambda *a, **k: [])
    for name in ("polly", "debby", "genie", "proactive"):
        monkeypatch.setattr(
            server_app, f"_ensure_default_{name}_agent", lambda *a, **k: frozenset()
        )


def test_a_new_database_gets_only_the_native_copilot_entry(stores: SimpleNamespace) -> None:
    assert "copilot" not in _seed(stores)

    assert stores.agent_store.get_by_name("copilot") is None
    assert stores.agent_store.get_by_name("copilot-native-ui") is not None


@pytest.mark.parametrize("allowlist", [None, "copilot"])
def test_the_old_copilot_row_is_hidden_but_kept(
    stores: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, allowlist: str | None
) -> None:
    if allowlist is not None:
        monkeypatch.setenv(SEEDED_AGENTS_ENV, allowlist)
    row_id = _seed_old_copilot_row(stores)

    assert "copilot" in _seed(stores)
    assert stores.agent_store.get(row_id) is not None


def test_an_operators_own_copilot_agent_stays_listed(stores: SimpleNamespace) -> None:
    # Registered with `server --agent`: a server agent under its own id.
    stores.agent_store.create(uuid.uuid4().hex, "copilot", "bundle/x")
    assert "copilot" not in _seed(stores)


@pytest.mark.parametrize("source", ["acp-config", "extra-dir"])
def test_an_operator_agent_that_took_over_the_old_row_stays_listed(
    stores: SimpleNamespace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, source: str
) -> None:
    _seed_old_copilot_row(stores)
    if source == "acp-config":
        entry = AcpAgentEntry(slug="copilot", name="Copilot", command="copilot --acp")
        monkeypatch.setattr("omnigent.onboarding.acp_auth.acp_agents", lambda *a, **k: [entry])
    else:
        spec = tmp_path / "copilot.yaml"
        spec.write_text("name: copilot\nexecutor:\n  harness: claude-sdk\nprompt: hi\n")
        monkeypatch.setenv(server_app._EXTRA_BUILTIN_AGENTS_ENV, str(spec))

    assert "copilot" not in _seed(stores)


async def test_agent_list_hides_the_old_row_but_not_a_persons_own_copilot(
    stores: SimpleNamespace, app: FastAPI, client: httpx.AsyncClient
) -> None:
    row_id = _seed_old_copilot_row(stores)
    app.state.suppressed_agent_names = _seed(stores)
    own_id = uuid.uuid4().hex
    stores.agent_store.create_user_agent(own_id, "copilot", f"{own_id}/bundle", None)
    fork_picker_agents.seed_advertised_acp_agents({"acp:copilot-cli": True})

    server_agents = (await client.get("/v1/agents?limit=100")).json()
    names = {agent["name"] for agent in server_agents["data"]}
    assert "copilot" not in names
    assert {"copilot-native-ui", "copilot-cli"} <= names
    own_agents = (await client.get("/v1/agents?scope=user")).json()
    assert [agent["id"] for agent in own_agents["data"]] == [own_id]

    # A session on the hidden row still opens on the headless harness.
    created = await client.post("/v1/sessions", json={"agent_id": row_id})
    assert created.status_code == 201, created.text
    session_id = created.json()["id"]
    session = (await client.get(f"/v1/sessions/{session_id}")).json()
    assert (session["agent_id"], session["harness"]) == (row_id, "copilot")
    agent = (await client.get(f"/v1/sessions/{session_id}/agent")).json()
    assert agent["harness"] == "copilot"


@pytest.fixture
def server(request: pytest.FixtureRequest, user: str | None) -> tuple[FastAPI, httpx.AsyncClient]:
    """The app and client of a single-user server, or of one with sign-in for a *user*."""
    prefix = "" if user is None else "auth_"
    return request.getfixturevalue(f"{prefix}app"), request.getfixturevalue(f"{prefix}client")


@pytest.mark.parametrize("user", [None, "alice@example.com"])
@pytest.mark.parametrize(
    ("chats", "hidden"),
    [
        ([], True),
        (["seeded"], True),
        (["own"], False),
        # Both would be one name to the web, which may then pick the seeded row.
        (["seeded", "own"], True),
    ],
)
async def test_a_persons_own_copilot_of_a_recent_chat_is_not_hidden(
    stores: SimpleNamespace,
    server: tuple[FastAPI, httpx.AsyncClient],
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
    user: str | None,
    chats: list[str],
    hidden: bool,
) -> None:
    app, client = server
    headers = {} if user is None else _as(user)
    # A single-user server stores the agents of its person under "local".
    monkeypatch.setenv("OMNIGENT_LOCAL_SINGLE_USER", "1" if user is None else "0")
    ids = {"seeded": _seed_old_copilot_row(stores), "own": uuid.uuid4().hex}
    app.state.suppressed_agent_names = _seed(stores)
    app.state.host_store = HostStore(db_uri)
    # An agent that only its chat has, as an uploaded one is.
    bundle = server_app._build_acp_bundle(harness="claude-sdk", name="copilot")
    location = f"{ids['own']}/bundle"
    stores.artifact_store.put(location, bundle)
    stores.agent_store.create_user_agent(ids["own"], "copilot", location, user or "local")
    for chat in chats:
        created = await client.post("/v1/sessions", json={"agent_id": ids[chat]}, headers=headers)
        assert created.status_code == 201, created.text

    listed = (await client.get("/v1/agents?limit=100", headers=headers)).json()

    assert ("copilot" in listed["suppressed_agent_names"]) is hidden
    assert "copilot" not in {agent["name"] for agent in listed["data"]}


def test_advertised_slugs_ignore_invalid_keys() -> None:
    readiness = {
        "acp": True,
        "acp:copilot-cli": True,
        "acp:Bad Slug": True,
        "acp:../x": True,
        "acp:": True,
        "acp:" + "a" * 100: True,
        "copilot": True,
    }

    assert fork_picker_agents.advertised_acp_slugs(readiness) == ["copilot-cli"]
    assert fork_picker_agents.advertised_acp_slugs(None) == []


def test_advertised_acp_agent_is_seeded_idempotently(stores: SimpleNamespace) -> None:
    _seed(stores)

    first = fork_picker_agents.seed_advertised_acp_agents({"acp:copilot-cli": True})
    second = fork_picker_agents.seed_advertised_acp_agents({"acp:copilot-cli": True})

    seeded = stores.agent_store.get_by_name("copilot-cli")
    assert first == ["copilot-cli"] and second == []
    assert seeded is not None and seeded.id == builtin_agent_id("copilot-cli")
    assert stores.artifact_store.get(seeded.bundle_location) is not None


def test_advertised_acp_agent_survives_a_restart(stores: SimpleNamespace) -> None:
    _seed(stores)
    fork_picker_agents.seed_advertised_acp_agents({"acp:copilot-cli": True})
    row_id = stores.agent_store.get_by_name("copilot-cli").id

    _seed(stores)
    fork_picker_agents.seed_advertised_acp_agents({"acp:copilot-cli": True})

    assert stores.agent_store.get_by_name("copilot-cli").id == row_id


def test_advertised_slug_cannot_take_over_a_packaged_or_foreign_agent(
    stores: SimpleNamespace,
) -> None:
    _seed(stores)
    foreign = stores.agent_store.create(uuid.uuid4().hex, "my-template", "bundle/x")

    created = fork_picker_agents.seed_advertised_acp_agents(
        {"acp:polly": True, "acp:grok": True, "acp:copilot": True, "acp:my-template": True}
    )

    assert created == []
    assert stores.agent_store.get_by_name("my-template").id == foreign.id


def test_advertised_agents_wait_for_startup_seeding_and_obey_the_allowlist(
    stores: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(fork_picker_agents, "_context", None)
    assert fork_picker_agents.seed_advertised_acp_agents({"acp:copilot-cli": True}) == []

    monkeypatch.setenv(SEEDED_AGENTS_ENV, "copilot")
    _seed(stores)
    assert fork_picker_agents.seed_advertised_acp_agents({"acp:copilot-cli": True}) == []
    assert stores.agent_store.get_by_name("copilot-cli") is None


def test_configured_acp_agent_is_unaffected(
    stores: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    entry = AcpAgentEntry(slug="gemini-cli", name="Gemini CLI", command="gemini --acp")
    monkeypatch.setattr("omnigent.onboarding.acp_auth.acp_agents", lambda *a, **k: [entry])
    _seed(stores)
    configured = stores.agent_store.get_by_name("gemini-cli")

    created = fork_picker_agents.seed_advertised_acp_agents({"acp:gemini-cli": True})

    assert created == []
    assert stores.agent_store.get_by_name("gemini-cli").bundle_location == (
        configured.bundle_location
    )


def test_a_host_connection_seeds_the_agents_it_advertises(stores: SimpleNamespace) -> None:
    _seed(stores)
    connection = SimpleNamespace(
        hello=SimpleNamespace(configured_harnesses={"acp:kimi-cli": True}), owner=None
    )

    asyncio.run(fork_picker_agents.seed_for_connection(None))
    assert stores.agent_store.get_by_name("kimi-cli") is None

    asyncio.run(fork_picker_agents.seed_for_connection(connection))
    assert stores.agent_store.get_by_name("kimi-cli") is not None


async def test_a_connecting_host_is_seeded_before_clients_are_told(
    stores: SimpleNamespace, db_uri: str, runtime_init: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed(stores)
    app = server_app.create_app(
        agent_store=stores.agent_store,
        file_store=SqlAlchemyFileStore(db_uri),
        conversation_store=SqlAlchemyConversationStore(db_uri),
        artifact_store=stores.artifact_store,
        agent_cache=stores.agent_cache,
        host_store=HostStore(db_uri),
    )
    seeded_when_told: list[bool] = []
    pushed: list[object] = []
    monkeypatch.setattr(
        server_app,
        "announce_hosts_changed",
        lambda _owner: seeded_when_told.append(
            stores.agent_store.get_by_name("kimi-cli") is not None
        ),
    )
    monkeypatch.setattr(ForkServer, "host_connected", lambda _self, conn: pushed.append(conn))

    registry = app.state.host_registry
    # Held so the tunnel stays open until the connect callback has run.
    host = await _connect_host(app, registry, configured_harnesses={"acp:kimi-cli": True})
    while not pushed:
        await asyncio.sleep(0.01)

    assert seeded_when_told == [True]
    assert pushed == [registry.get(_HOST_ID)]
    await host.send_input({"type": "websocket.disconnect", "code": 1000})


def _hello(*advertised: str, **former: str) -> SimpleNamespace:
    ids = {old.replace("_", "-"): now for old, now in former.items()}
    return SimpleNamespace(
        configured_harnesses={f"acp:{slug}": True for slug in advertised}, acp_former_ids=ids
    )


def _connection(hello: SimpleNamespace, owner: str | None = None) -> SimpleNamespace:
    return SimpleNamespace(hello=hello, owner=owner)


def _row_harness(stores: SimpleNamespace, name: str) -> str:
    row = stores.agent_store.get_by_name(name)
    spec = stores.agent_cache.load(row.id, row.bundle_location, expand_env=True).spec
    return spec.executor.config["harness"]


async def test_the_row_of_a_former_id_is_hidden_and_runs_as_the_built_in(
    stores: SimpleNamespace, app: FastAPI, client: httpx.AsyncClient
) -> None:
    app.state.suppressed_agent_names = _seed(stores)
    fork_picker_agents.seed_advertised_acp_agents({"acp:copilot-acp": True})
    old_id = stores.agent_store.get_by_name("copilot-acp").id
    hello = _hello("copilot-cli", copilot_acp="copilot-cli")
    app.state.host_registry = SimpleNamespace(
        online_host_ids=lambda: ["h1"], get=lambda _id: _connection(hello)
    )
    fork_picker_agents.use_app(app)

    await fork_picker_agents.seed_for_connection(_connection(hello))

    listed = (await client.get("/v1/agents?limit=100")).json()
    names = {agent["name"] for agent in listed["data"]}
    assert "copilot-cli" in names and "copilot-acp" not in names
    assert "copilot-acp" in listed["suppressed_agent_names"]
    # A saved default opens the row by id; its name is not one of the hidden ones.
    pinned = (await client.get(f"/v1/agents/{old_id}")).json()
    assert (pinned["id"], pinned["name"], pinned["harness"]) == (
        old_id,
        "copilot-cli",
        "acp:copilot-cli",
    )
    created = await client.post("/v1/sessions", json={"agent_id": old_id})
    assert created.status_code == 201, created.text
    session = (await client.get(f"/v1/sessions/{created.json()['id']}")).json()
    assert (session["agent_id"], session["harness"]) == (old_id, "acp:copilot-cli")

    # An older host that still advertises the id gets its row back.
    hello = _hello("copilot-acp")
    await fork_picker_agents.seed_for_connection(_connection(hello))
    listed = (await client.get("/v1/agents?limit=100")).json()
    assert "copilot-acp" in {agent["name"] for agent in listed["data"]}
    assert _row_harness(stores, "copilot-acp") == "acp:copilot-acp"


@pytest.mark.parametrize(
    ("hellos", "harness", "hidden"),
    [
        ([_hello("copilot-cli", old="copilot-cli")], "acp:copilot-cli", True),
        ([_hello("copilot-cli--old", old="copilot-cli--old")], "acp:copilot-cli--old", True),
        # Another connected host still has an agent with that id.
        ([_hello("copilot-cli", old="copilot-cli"), _hello("old")], "acp:old", False),
        # Two hosts disagree: each resolves its own.
        (
            [
                _hello("copilot-cli", old="copilot-cli"),
                _hello("copilot-cli--old", old="copilot-cli--old"),
            ],
            "acp:old",
            True,
        ),
        # A host can only name a built-in agent that it has.
        ([_hello("kimi-cli", old="kimi-cli")], "acp:old", False),
        ([_hello(old="copilot-cli")], "acp:old", False),
        ([SimpleNamespace(configured_harnesses={"acp:copilot-cli": True})], "acp:old", False),
    ],
)
def test_when_a_former_row_follows_its_entry(
    stores: SimpleNamespace, hellos: list[SimpleNamespace], harness: str, hidden: bool
) -> None:
    _seed(stores)
    fork_picker_agents.seed_advertised_acp_agents({"acp:old": True})

    connections = [_connection(hello) for hello in hellos]
    assert fork_picker_agents.point_former_rows(connections) == ({"old"} if hidden else set())
    assert _row_harness(stores, "old") == harness


def test_a_former_id_changes_no_foreign_or_missing_row(stores: SimpleNamespace) -> None:
    _seed(stores)
    foreign = stores.agent_store.create(uuid.uuid4().hex, "mine", "bundle/x")
    hello = _hello("copilot-cli", mine="copilot-cli", absent="copilot-cli", polly="copilot-cli")

    assert fork_picker_agents.point_former_rows([_connection(hello)]) == frozenset()
    assert stores.agent_store.get_by_name("mine").bundle_location == foreign.bundle_location
    assert stores.agent_store.get_by_name("absent") is None


ALICE, BOB = "alice@example.com", "bob@example.com"


@pytest.fixture()
def two_people(
    stores: SimpleNamespace, auth_app: FastAPI, db_uri: str, monkeypatch: pytest.MonkeyPatch
) -> SimpleNamespace:
    """Alice's host has ``my-tool`` and Bob's ``bob-tool``; the server has two agents of its own.

    ``left-over`` is a row from an earlier version whose host is gone.
    """
    entry = AcpAgentEntry(slug="house-acp", name="House", command="house --acp")
    monkeypatch.setattr("omnigent.onboarding.acp_auth.acp_agents", lambda *a, **k: [entry])
    _seed(stores)
    fork_picker_agents.seed_advertised_acp_agents({"acp:left-over": True})
    auth_app.state.suppressed_agent_names = _seed(stores)
    stores.agent_store.create(uuid.uuid4().hex, "registered", "bundle/x")
    hosts = auth_app.state.host_store = HostStore(db_uri)
    ids = {}
    for owner, slug in ((ALICE, "my-tool"), (BOB, "bob-tool")):
        ids[owner] = uuid.uuid4().hex
        # Every host also reports the server's agent; that does not make it a host's.
        readiness: dict[str, bool | str] = {f"acp:{slug}": True, "acp:house-acp": True}
        hosts.upsert_on_connect(ids[owner], "laptop", owner, configured_harnesses=readiness)
        fork_picker_agents.seed_advertised_acp_agents(readiness, owner)
    return SimpleNamespace(app=auth_app, hosts=hosts, host_ids=ids)


def _as(user: str) -> dict[str, str]:
    return {"X-Forwarded-Email": user}


HOST_ADDED = {"my-tool", "bob-tool", "left-over"}


async def _offered(client: httpx.AsyncClient, user: str) -> tuple[set[str], set[str]]:
    """Return the host-added and own agents *user* is offered, and the hidden names they read."""
    listed = (await client.get("/v1/agents?limit=100", headers=_as(user))).json()
    names = {agent["name"] for agent in listed["data"]}
    assert {"house-acp", "registered", "claude-native-ui"} <= names
    return names & HOST_ADDED, HOST_ADDED & set(listed["suppressed_agent_names"])


async def test_a_person_is_offered_only_the_agents_of_their_own_hosts(
    two_people: SimpleNamespace, auth_client: httpx.AsyncClient
) -> None:
    assert await _offered(auth_client, ALICE) == ({"my-tool"}, set())
    assert await _offered(auth_client, BOB) == ({"bob-tool"}, set())

    for name, status in (("my-tool", 200), ("bob-tool", 404), ("left-over", 404)):
        url = f"/v1/agents/{builtin_agent_id(name)}"
        assert (await auth_client.get(url, headers=_as(ALICE))).status_code == status, name


async def test_an_agent_leaves_with_its_host_but_its_chats_stay(
    two_people: SimpleNamespace, auth_client: httpx.AsyncClient
) -> None:
    agent_id = builtin_agent_id("my-tool")
    created = await auth_client.post(
        "/v1/sessions", json={"agent_id": agent_id}, headers=_as(ALICE)
    )
    assert created.status_code == 201, created.text

    # The picker marks the agents of an offline host itself.
    two_people.hosts.set_offline(two_people.host_ids[ALICE])
    assert await _offered(auth_client, ALICE) == ({"my-tool"}, set())

    # Named as hidden, or the web would offer it again from Alice's recent chats.
    two_people.hosts.delete_host(two_people.host_ids[ALICE])
    assert await _offered(auth_client, ALICE) == (set(), {"my-tool"})
    assert await _offered(auth_client, BOB) == ({"bob-tool"}, set())

    url = f"/v1/sessions/{created.json()['id']}"
    session = await auth_client.get(url, headers=_as(ALICE))
    assert (session.status_code, session.json()["agent_id"]) == (200, agent_id)
    agent = await auth_client.get(f"{url}/agent", headers=_as(ALICE))
    assert (agent.json()["name"], agent.json()["harness"]) == ("my-tool", "acp:my-tool")


def _chat_reads(statements: list[str]) -> int:
    return sum("FROM conversations" in statement for statement in statements)


async def test_opening_the_list_again_does_not_read_the_chats_again(
    two_people: SimpleNamespace, auth_client: httpx.AsyncClient, db_uri: str
) -> None:
    async def reads() -> int:
        with recorded_statements(db_uri) as seen:
            assert await _offered(auth_client, ALICE) == ({"my-tool"}, set())
        return _chat_reads(seen)

    assert await reads() > 0
    assert await reads() == 0
    created = await auth_client.post(
        "/v1/sessions", json={"agent_id": builtin_agent_id("my-tool")}, headers=_as(ALICE)
    )
    assert created.status_code == 201, created.text
    assert await reads() == 0

    # The agent leaves right after that chat, so the chats are read again at once.
    two_people.hosts.delete_host(two_people.host_ids[ALICE])
    assert await _offered(auth_client, ALICE) == (set(), {"my-tool"})
    assert await _offered(auth_client, BOB) == ({"bob-tool"}, set())


async def test_a_hidden_packaged_agent_alone_reads_no_chats(
    two_people: SimpleNamespace, auth_client: httpx.AsyncClient, db_uri: str
) -> None:
    two_people.app.state.suppressed_agent_names |= HOST_ADDED | {"codex-native-ui"}
    with recorded_statements(db_uri) as seen:
        listed = await auth_client.get("/v1/agents?limit=100", headers=_as(ALICE))
    assert "codex-native-ui" in listed.json()["suppressed_agent_names"]
    assert _chat_reads(seen) == 0


async def test_a_person_cannot_start_an_agent_on_another_persons_host(
    two_people: SimpleNamespace, auth_client: httpx.AsyncClient
) -> None:
    body = {
        "agent_id": builtin_agent_id("my-tool"),
        "host_id": two_people.host_ids[ALICE],
        "workspace": "/work",
    }
    started = await auth_client.post("/v1/sessions", json=body, headers=_as(BOB))
    assert started.status_code in (403, 404), started.text


async def test_the_former_id_of_another_persons_agent_is_not_named(
    two_people: SimpleNamespace, auth_client: httpx.AsyncClient
) -> None:
    readiness: dict[str, bool | str] = {"acp:copilot-cli": True}
    two_people.hosts.upsert_on_connect(
        two_people.host_ids[ALICE], "laptop", ALICE, configured_harnesses=readiness
    )
    hello = _hello("copilot-cli", my_tool="copilot-cli")
    two_people.app.state.host_registry = SimpleNamespace(
        online_host_ids=lambda: ["h1"], get=lambda _id: _connection(hello, ALICE)
    )
    fork_picker_agents.use_app(two_people.app)
    await fork_picker_agents.seed_for_connection(_connection(hello, ALICE))

    assert await _offered(auth_client, ALICE) == (set(), set())
    assert await _offered(auth_client, BOB) == ({"bob-tool"}, set())
    # Alice's saved default still opens as the agent it became; Bob has no such agent.
    url = f"/v1/agents/{builtin_agent_id('my-tool')}"
    assert (await auth_client.get(url, headers=_as(ALICE))).json()["name"] == "copilot-cli"
    assert (await auth_client.get(url, headers=_as(BOB))).status_code == 404


async def test_a_single_user_server_offers_the_agents_a_host_has(
    stores: SimpleNamespace, app: FastAPI, client: httpx.AsyncClient, db_uri: str
) -> None:
    app.state.suppressed_agent_names = _seed(stores)
    hosts = app.state.host_store = HostStore(db_uri)
    host_id = uuid.uuid4().hex

    def report(*slugs: str) -> None:
        readiness: dict[str, bool | str] = {f"acp:{slug}": True for slug in slugs}
        hosts.upsert_on_connect(host_id, "laptop", "local", configured_harnesses=readiness)
        fork_picker_agents.seed_advertised_acp_agents(readiness, "local")

    async def offered() -> tuple[set[str], set[str]]:
        listed = (await client.get("/v1/agents?limit=100")).json()
        names = {agent["name"] for agent in listed["data"]}
        return names & {"kept", "gone"}, {"kept", "gone"} & set(listed["suppressed_agent_names"])

    report("kept", "gone")
    agent_url = f"/v1/agents/{builtin_agent_id('gone')}"
    created = await client.post("/v1/sessions", json={"agent_id": builtin_agent_id("gone")})
    assert created.status_code == 201, created.text
    assert await offered() == ({"kept", "gone"}, set())

    # Deleted on the host. Named as hidden, or the web would offer it from the recent chat.
    report("kept")
    assert await offered() == ({"kept"}, {"gone"})
    assert (await client.get(agent_url)).status_code == 404
    kept_chat = await client.get(f"/v1/sessions/{created.json()['id']}/agent")
    assert (kept_chat.json()["name"], kept_chat.json()["harness"]) == ("gone", "acp:gone")

    # An offline host keeps its agents, also after a server restart.
    hosts.set_offline(host_id)
    app.state.suppressed_agent_names = _seed(stores)
    app.state.host_store = HostStore(db_uri)
    assert await offered() == ({"kept"}, {"gone"})

    report("kept", "gone")
    assert await offered() == ({"kept", "gone"}, set())
    assert (await client.get(agent_url)).status_code == 200


async def test_a_host_that_has_not_checked_its_harnesses_keeps_its_agents(
    stores: SimpleNamespace, app: FastAPI, client: httpx.AsyncClient, db_uri: str
) -> None:
    app.state.suppressed_agent_names = _seed(stores)
    hosts = app.state.host_store = HostStore(db_uri)
    host_id = uuid.uuid4().hex
    readiness: dict[str, bool | str] = {"acp:kept": True}
    hosts.upsert_on_connect(host_id, "laptop", "local", configured_harnesses=readiness)
    fork_picker_agents.seed_advertised_acp_agents(readiness, "local")

    # It connects again: nothing is said until the startup check ends, or if that fails.
    hosts.upsert_on_connect(host_id, "laptop", "local")

    listed = (await client.get("/v1/agents?limit=100")).json()
    assert "kept" in {agent["name"] for agent in listed["data"]}


async def test_on_a_shared_server_such_a_host_keeps_only_its_owners_agents(
    two_people: SimpleNamespace, auth_client: httpx.AsyncClient
) -> None:
    two_people.hosts.upsert_on_connect(two_people.host_ids[ALICE], "laptop", ALICE)

    assert await _offered(auth_client, ALICE) == ({"my-tool"}, set())
    assert await _offered(auth_client, BOB) == ({"bob-tool"}, set())


@pytest.fixture()
def client_with(
    two_people: SimpleNamespace,
    client_for: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> Any:
    """Start a server with the given features on the database of ``two_people``."""
    specs = {k: v for k, v in sessions.AGENT_SPECS.items() if k != sessions.NATIVE_AGENT_ID}
    monkeypatch.setattr(sessions, "AGENT_SPECS", specs)  # The seeding added that one.
    return client_for


def _add_host_agents(stores: SimpleNamespace, count: int) -> None:
    """Add *count* agents of a host that is neither Alice's nor Bob's."""
    bundle = stores.agent_store.get(builtin_agent_id("left-over")).bundle_location
    for number in range(count):
        name = f"tool-{number}"
        stores.agent_store.create(builtin_agent_id(name), name, bundle)


async def test_200_agents_of_other_hosts_cost_no_extra_statement(
    stores: SimpleNamespace,
    two_people: SimpleNamespace,
    auth_client: httpx.AsyncClient,
    db_uri: str,
) -> None:
    async def statements() -> int:
        fork_picker_agents._context.recent_agents.clear()
        with recorded_statements(db_uri) as seen:
            listed = await auth_client.get("/v1/agents?limit=1000", headers=_as(BOB))
        assert not [a for a in listed.json()["data"] if a["name"].startswith("tool-")]
        return len(seen)

    few = await statements()
    _add_host_agents(stores, 200)
    assert await statements() == few


async def test_a_project_role_uses_the_agents_of_the_owners_hosts(
    stores: SimpleNamespace,
    two_people: SimpleNamespace,
    client_with: Any,
    db_uri: str,
) -> None:
    client = client_with("factory")
    project_id, role_id = await _project_with_identity(client, db_uri, factory_on=True)
    SqlAlchemyProjectStore(db_uri).update(
        project_id,
        user_id=ALICE,
        config={"host_id": two_people.host_ids[ALICE], "workspace": "/work"},
    )
    _share(db_uri, project_id, LEVEL_MANAGE)
    url = f"/v1/projects/{project_id}/factory/identities/{role_id}/placement"

    async def view() -> tuple[dict[str, Any], list[str]]:
        with recorded_statements(db_uri) as seen:
            answer = await client.get(url, headers=_as(BOB))
        assert answer.status_code == 200, answer.text
        return answer.json(), seen

    async def choose(name: str) -> httpx.Response:
        body = {
            "agent": {"from": "server", "agent_id": builtin_agent_id(name)},
            "expected": (await view())[0]["expected"],
        }
        return await client.put(url, json=body, headers=_as(BOB))

    shown, _ = await view()
    labels = {choice["label"] for choice in shown["choices"]["agent"]}
    assert labels & (HOST_ADDED | {"house-acp"}) == {"my-tool", "house-acp"}

    refused = await choose("bob-tool")
    assert refused.status_code == 422, refused.text
    assert "does not have this agent" in refused.text
    assert (await choose("my-tool")).status_code == 200
    assert "agent" not in (await view())[0]["unavailable"]

    two_people.hosts.delete_host(two_people.host_ids[ALICE])
    shown, few = await view()
    assert "does not have this agent" in shown["unavailable"]["agent"]
    assert shown["agent_name"] == "my-tool"

    _add_host_agents(stores, 200)
    _, many = await view()
    assert len([sql for sql in many if "FROM hosts" in sql]) == len(
        [sql for sql in few if "FROM hosts" in sql]
    )
    # The saved agent is no longer on the page of 100, so it is read by itself.
    assert len(many) <= len(few) + 3


async def test_a_schedule_names_an_agent_its_reader_is_not_offered(
    two_people: SimpleNamespace,
    client_with: Any,
    db_uri: str,
) -> None:
    schedules = SqlAlchemyScheduledTaskStore(db_uri)
    client = client_with("automations_v2", scheduled_tasks=schedules)
    permissions = SqlAlchemyPermissionStore(db_uri)
    permissions.ensure_user(BOB)
    names = {uuid.uuid4().hex: "my-tool", uuid.uuid4().hex: "left-over"}
    for task_id, name in names.items():
        agent_id = builtin_agent_id(name)
        schedules.create(task_id, name, "Go", "FREQ=DAILY", ALICE, agent_id, "UTC")
        permissions.grant_for_scheduled_task(BOB, task_id, LEVEL_READ)
    two_people.hosts.delete_host(two_people.host_ids[ALICE])

    for user, path in ((BOB, "/v1/scheduled-tasks/shared"), (ALICE, "/v1/scheduled-tasks")):
        fork_picker_agents._schedule_agents.clear()
        with recorded_statements(db_uri) as seen:
            listed = (await client.get(path, headers=_as(user))).json()["scheduled_tasks"]
        assert {row["id"]: row["agent_name"] for row in listed} == names
        assert len([sql for sql in seen if "FROM agents" in sql]) == 1

        fork_picker_agents._schedule_agents.clear()
        for task_id, name in names.items():
            read = await client.get(f"/v1/scheduled-tasks/{task_id}", headers=_as(user))
            assert read.json()["agent_name"] == name


async def test_an_agent_registered_by_the_operator_is_not_a_hosts(
    stores: SimpleNamespace,
    two_people: SimpleNamespace,
    auth_client: httpx.AsyncClient,
    tmp_path: Path,
) -> None:
    """``server --agent`` with the name of an agent that Alice's host added before."""
    bundle = server_app._build_acp_bundle(harness="acp:my-tool", name="my-tool")
    source = extract_safe(bundle, tmp_path / "source")
    _preregister_agent(source, stores.agent_store, stores.artifact_store, stores.agent_cache)

    assert (await _offered(auth_client, BOB))[0] == {"bob-tool", "my-tool"}
    assert fork_picker_agents.seed_advertised_acp_agents({"acp:my-tool": True}) == []


def test_a_host_cannot_take_over_a_packaged_agent_it_names(stores: SimpleNamespace) -> None:
    """``genie`` is reserved; ``new-packaged`` is one a later upstream version adds."""
    _seed(stores)
    for name in ("genie", "new-packaged"):
        server_app._ensure_builtin_agent(
            stores.agent_store,
            stores.artifact_store,
            stores.agent_cache,
            name=name,
            bundle_bytes=server_app._build_acp_bundle(harness="claude-sdk", name=name),
        )

    assert (
        fork_picker_agents.seed_advertised_acp_agents(
            {"acp:genie": True, "acp:new-packaged": True}
        )
        == []
    )
    hello = _hello("copilot-cli", genie="copilot-cli", new_packaged="copilot-cli")
    assert fork_picker_agents.point_former_rows([_connection(hello)]) == frozenset()
    assert _row_harness(stores, "genie") == _row_harness(stores, "new-packaged") == "claude-sdk"
