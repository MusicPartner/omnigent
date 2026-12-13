"""Tests for the Copilot and host-advertised ACP picker agents."""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from omnigent._fork.server_app import ForkServer
from omnigent.db.utils import builtin_agent_id
from omnigent.onboarding.acp_auth import AcpAgentEntry
from omnigent.runtime.agent_cache import AgentCache
from omnigent.server import app as server_app
from omnigent.server import fork_picker_agents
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


def _seed(stores: SimpleNamespace, allowlist: frozenset[str] | None = None) -> frozenset[str]:
    return server_app._ensure_default_acp_agents(
        stores.agent_store, stores.artifact_store, stores.agent_cache, allowlist
    )


@pytest.fixture(autouse=True)
def no_configured_acp(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("omnigent.onboarding.acp_auth.acp_agents", lambda *a, **k: [])


def test_copilot_agent_seeded_once_with_copilot_harness(stores: SimpleNamespace) -> None:
    owned = _seed(stores)
    first = stores.agent_store.get_by_name("copilot")
    _seed(stores)
    second = stores.agent_store.get_by_name("copilot")

    assert first is not None and second is not None
    assert first.id == second.id == builtin_agent_id("copilot")
    assert "copilot" in owned
    assert stores.artifact_store.get(first.bundle_location) is not None


def test_copilot_agent_is_owned_but_not_seeded_outside_allowlist(stores: SimpleNamespace) -> None:
    owned = _seed(stores, frozenset())

    assert "copilot" in owned
    assert stores.agent_store.get_by_name("copilot") is None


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

    _seed(stores, frozenset({"copilot"}))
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
