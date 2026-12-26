"""Tests for the host-advertised ACP picker agents and the hidden headless Copilot row."""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

from omnigent._fork.server_app import ForkServer
from omnigent.db.utils import builtin_agent_id
from omnigent.onboarding.acp_auth import AcpAgentEntry
from omnigent.runtime.agent_cache import AgentCache
from omnigent.server import app as server_app
from omnigent.server import fork_picker_agents
from omnigent.server.seeded_agents import SEEDED_AGENTS_ENV
from omnigent.stores.agent_store.sqlalchemy_store import SqlAlchemyAgentStore
from omnigent.stores.artifact_store.local import LocalArtifactStore
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.file_store.sqlalchemy_store import SqlAlchemyFileStore
from omnigent.stores.host_store import HostStore
from tests.server.integration.test_hosts_api import _HOST_ID, _connect_host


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
        hello=SimpleNamespace(configured_harnesses={"acp:kimi-cli": True})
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
        online_host_ids=lambda: ["h1"], get=lambda _id: SimpleNamespace(hello=hello)
    )
    fork_picker_agents.use_app(app)

    await fork_picker_agents.seed_for_connection(SimpleNamespace(hello=hello))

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
    await fork_picker_agents.seed_for_connection(SimpleNamespace(hello=hello))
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

    assert fork_picker_agents.point_former_rows(hellos) == ({"old"} if hidden else set())
    assert _row_harness(stores, "old") == harness


def test_a_former_id_changes_no_foreign_or_missing_row(stores: SimpleNamespace) -> None:
    _seed(stores)
    foreign = stores.agent_store.create(uuid.uuid4().hex, "mine", "bundle/x")
    hello = _hello("copilot-cli", mine="copilot-cli", absent="copilot-cli", polly="copilot-cli")

    assert fork_picker_agents.point_former_rows([hello]) == frozenset()
    assert stores.agent_store.get_by_name("mine").bundle_location == foreign.bundle_location
    assert stores.agent_store.get_by_name("absent") is None
