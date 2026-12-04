"""Tests for the Copilot and host-advertised ACP picker agents."""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from omnigent.db.utils import builtin_agent_id
from omnigent.onboarding.acp_auth import AcpAgentEntry
from omnigent.runtime.agent_cache import AgentCache
from omnigent.server import app as server_app
from omnigent.server import fork_picker_agents
from omnigent.stores.agent_store.sqlalchemy_store import SqlAlchemyAgentStore
from omnigent.stores.artifact_store.local import LocalArtifactStore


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


def test_host_callbacks_seed_before_the_original_callback(
    stores: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed(stores)
    connection = SimpleNamespace(
        hello=SimpleNamespace(configured_harnesses={"acp:kimi-cli": True})
    )
    registry = SimpleNamespace(get=lambda host_id: connection if host_id == "host-1" else None)
    calls: list[tuple[str, str | None, bool]] = []

    async def original_callback(host_id: str, owner: str | None) -> None:
        calls.append((host_id, owner, stores.agent_store.get_by_name("kimi-cli") is not None))

    seen: dict[str, object] = {}

    def original_router(host_registry: object, host_store: object, **kwargs: object) -> str:
        seen.update(kwargs)
        return "router"

    wrapped = fork_picker_agents.wrap_create_host_tunnel_router(original_router, None)
    assert wrapped(registry, object(), on_host_connect=original_callback) == "router"
    on_connect = seen["on_host_connect"]
    assert callable(seen["on_host_update"]) and callable(on_connect)

    asyncio.run(on_connect("host-1", "owner"))

    assert calls == [("host-1", "owner", True)]
