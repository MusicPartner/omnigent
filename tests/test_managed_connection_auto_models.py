"""A hand-configured managed connection still runs: missing models are picked automatically."""

from __future__ import annotations

import logging
from typing import Any

import httpx
import pytest

from omnigent.gateway_discovery import gateway_policy_from_config
from omnigent.managed_connections import ManagedConnectionError, ManagedConnections
from omnigent.runner.managed_connection_delivery import (
    DeliveredConnection,
    claude_env,
    codex_config_overrides,
)
from omnigent.stores.credential_store.local_cipher import LocalSecretCipher
from omnigent.stores.credential_store.sqlalchemy_store import CredentialStore

KEY = "sk-inference-1234567890abcdef"
ORIGIN = "https://gateway.example.com"
LISTED = {
    "data": [
        {"id": "gpt-6-astra"},
        {"id": "gpt-6-luna"},
        {"id": "claude-opus-5"},
        {"id": "claude-haiku-5"},
    ]
}


class _Gateway:
    """A generic gateway whose model list can be switched off."""

    def __init__(self) -> None:
        self.up = True
        self.calls = 0
        self.listed: dict[str, Any] = LISTED

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls += 1
        if not self.up:
            raise httpx.ConnectError("down")
        assert request.url.path == "/v1/models"
        return httpx.Response(200, json=self.listed)


@pytest.fixture()
def gateway() -> _Gateway:
    return _Gateway()


@pytest.fixture()
def service(db_uri: str, gateway: _Gateway) -> ManagedConnections:
    connections = ManagedConnections(CredentialStore(db_uri, LocalSecretCipher(b"k" * 32)))
    connections.gateway_policy = gateway_policy_from_config(
        {"managed_connections": {"allowed_gateway_origins": [ORIGIN]}}
    )
    connections.gateway_transport = httpx.MockTransport(gateway)
    return connections


def _create(service: ManagedConnections, **extra: Any) -> str:
    body = {"name": "Team", "gateway_url": ORIGIN, "route": "/v1", "api_key": KEY, **extra}
    created = service.create(body, user_id="alice", allow_shared=False)
    return created.id


def _defaults(service: ManagedConnections, connection_id: str) -> dict[str, str]:
    connection = service.get(connection_id, user_id="alice")
    assert connection is not None
    delivered = DeliveredConnection(connection_id, connection.base_url, KEY, connection.models)
    return {
        family: model["id"]
        for family in connection.harnesses
        if (model := delivered.default_model(family)) is not None
    }


def test_an_empty_model_list_gets_a_small_default_per_harness(
    service: ManagedConnections, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    connection_id = _create(service)
    filled = service.fill_auto_models(connection_id, user_id="alice")
    assert filled is not None
    assert _defaults(service, connection_id) == {
        "claude": "claude-haiku-5",
        "codex": "gpt-6-luna",
        "copilot": "gpt-6-luna",
    }
    assert all(m["auto"] for m in filled.models)
    assert filled.to_response()["auto_models"]["status"] == "ok"
    assert KEY not in caplog.text
    assert KEY not in str(filled.to_response())


def _offered(service: ManagedConnections, connection_id: str) -> dict[str, list[str]]:
    """The model ids each harness of the connection is offered, as a session picker lists them."""
    from omnigent.gateway_models import models_for_family

    connection = service.get(connection_id, user_id="alice")
    assert connection is not None
    return {
        family: [m["id"] for m in models_for_family(connection.models, family)]
        for family in connection.harnesses
    }


def test_every_suitable_model_is_offered_with_the_cheapest_as_default(
    service: ManagedConnections,
) -> None:
    connection_id = _create(service)
    filled = service.fill_auto_models(connection_id, user_id="alice")
    assert filled is not None
    offered = _offered(service, connection_id)
    assert sorted(offered["codex"]) == ["gpt-6-astra", "gpt-6-luna"]
    assert sorted(offered["claude"]) == ["claude-haiku-5", "claude-opus-5"]
    assert len(offered["copilot"]) == 4
    assert _defaults(service, connection_id) == {
        "claude": "claude-haiku-5",
        "codex": "gpt-6-luna",
        "copilot": "gpt-6-luna",
    }
    assert all(m["auto"] for m in filled.models)


def test_a_later_pick_drops_models_the_gateway_no_longer_lists(
    service: ManagedConnections, gateway: _Gateway
) -> None:
    connection_id = _create(service, harnesses=["codex"])
    service.fill_auto_models(connection_id, user_id="alice")
    gateway.listed = {"data": [{"id": "gpt-6-astra"}]}
    filled = service.fill_auto_models(connection_id, user_id="alice")
    assert filled is not None
    assert [(m["id"], m.get("default")) for m in filled.models] == [("gpt-6-astra", True)]


def test_more_suitable_models_than_a_connection_holds_keeps_the_default_first(
    service: ManagedConnections, gateway: _Gateway
) -> None:
    gateway.listed = {
        "data": [{"id": f"gpt-6-astra-{n}"} for n in range(70)] + [{"id": "gpt-6-luna"}]
    }
    connection_id = _create(service, harnesses=["codex"], models=[])
    filled = service.fill_auto_models(connection_id, user_id="alice")
    assert filled is not None
    assert len(filled.models) == 64
    assert filled.models[0]["id"] == "gpt-6-luna" and filled.models[0]["default"] is True
    assert [m["id"] for m in filled.models[1:4]] == [
        "gpt-6-astra-0",
        "gpt-6-astra-1",
        "gpt-6-astra-2",
    ]
    assert filled.auto_models is not None
    assert filled.auto_models["status"] == "ok"
    assert filled.auto_models["trimmed"] == 7
    assert "7 suitable models were left out" in filled.auto_models["message"]


def test_configured_models_win_and_only_the_gaps_are_filled(service: ManagedConnections) -> None:
    connection_id = _create(
        service, harnesses=["claude", "codex"], models=[{"id": "claude-opus-5", "default": True}]
    )
    filled = service.fill_auto_models(connection_id, user_id="alice")
    assert filled is not None
    assert [m["id"] for m in filled.configured_models] == ["claude-opus-5"]
    assert [
        (m["id"], m["harnesses"], m.get("default")) for m in filled.models if m.get("auto")
    ] == [
        ("gpt-6-luna", ["codex"], True),
        ("gpt-6-astra", ["codex"], None),
    ]
    assert _defaults(service, connection_id) == {"claude": "claude-opus-5", "codex": "gpt-6-luna"}


def test_a_failed_discovery_never_blocks_saving_and_keeps_the_last_pick(
    service: ManagedConnections, gateway: _Gateway
) -> None:
    connection_id = _create(service, harnesses=["codex"])
    service.fill_auto_models(connection_id, user_id="alice")
    gateway.up = False
    updated = service.update(connection_id, {"name": "Renamed"}, user_id="alice", is_admin=False)
    assert updated is not None
    filled = service.fill_auto_models(connection_id, user_id="alice")
    assert filled is not None
    assert filled.auto_models is not None
    assert filled.auto_models["status"] == "failed"
    assert filled.auto_models["message"] == f"Cannot reach {ORIGIN} (ConnectError)"
    assert _defaults(service, connection_id) == {"codex": "gpt-6-luna"}


def test_without_any_discovery_the_harness_default_stays_and_the_reason_is_recorded(
    service: ManagedConnections, gateway: _Gateway
) -> None:
    gateway.up = False
    connection_id = _create(service, harnesses=["codex"])
    filled = service.fill_auto_models(connection_id, user_id="alice")
    assert filled is not None
    assert filled.models == ()
    assert filled.auto_models is not None
    assert filled.auto_models["status"] == "failed"
    assert filled.auto_models["families"] == ["codex"]
    delivered = DeliveredConnection(connection_id, filled.base_url, KEY, filled.models)
    # No model pinned: Codex runs on its own default.
    assert not any(o.startswith("model=") for o in codex_config_overrides(delivered))
    assert "ANTHROPIC_MODEL" not in claude_env(delivered)


def test_an_explicit_selection_replaces_the_automatic_default(service: ManagedConnections) -> None:
    connection_id = _create(service, harnesses=["codex"])
    service.fill_auto_models(connection_id, user_id="alice")
    current = service.get(connection_id, user_id="alice")
    assert current is not None
    # The form sends the automatic pick back along with the chosen model.
    chosen = [*current.models, {"id": "gpt-6-astra", "default": True, "harnesses": ["codex"]}]
    service.update(connection_id, {"models": chosen}, user_id="alice", is_admin=False)
    filled = service.fill_auto_models(connection_id, user_id="alice")
    assert filled is not None
    assert filled.models == ({"id": "gpt-6-astra", "default": True, "harnesses": ["codex"]},)
    assert filled.auto_models is None


def test_a_session_start_retries_once_a_minute_when_a_harness_has_no_model(
    service: ManagedConnections, gateway: _Gateway
) -> None:
    gateway.up = False
    connection_id = _create(service, harnesses=["codex"])
    service.fill_auto_models(connection_id, user_id="alice")
    gateway.up = True
    first = service.ensure_auto_models(connection_id, user_id="alice")
    assert first is not None
    assert [m["id"] for m in first.models] == ["gpt-6-luna", "gpt-6-astra"]
    calls = gateway.calls
    # Nothing missing any more: no gateway call.
    service.ensure_auto_models(connection_id, user_id="alice")
    assert gateway.calls == calls


def test_ensure_waits_between_failed_tries(service: ManagedConnections, gateway: _Gateway) -> None:
    gateway.up = False
    connection_id = _create(service, harnesses=["codex"])
    service.ensure_auto_models(connection_id, user_id="alice")
    calls = gateway.calls
    service.ensure_auto_models(connection_id, user_id="alice")
    assert gateway.calls == calls


def test_an_unlisted_gateway_cannot_be_saved_when_the_operator_lists_gateways(
    service: ManagedConnections,
) -> None:
    with pytest.raises(ManagedConnectionError, match="allowed gateways"):
        service.create(
            {"name": "X", "gateway_url": "https://other.example.com", "api_key": KEY},
            user_id="alice",
            allow_shared=False,
        )
    connection_id = _create(service)
    with pytest.raises(ManagedConnectionError, match="allowed gateways"):
        service.update(
            connection_id,
            {"gateway_url": "https://other.example.com", "api_key": KEY},
            user_id="alice",
            is_admin=False,
        )


def test_without_an_allow_list_connections_save_but_nothing_is_called(
    db_uri: str, gateway: _Gateway
) -> None:
    connections = ManagedConnections(CredentialStore(db_uri, LocalSecretCipher(b"k" * 32)))
    connections.gateway_transport = httpx.MockTransport(gateway)
    connection_id = _create(connections)
    filled = connections.fill_auto_models(connection_id, user_id="alice")
    assert filled is not None
    assert filled.auto_models is not None
    assert filled.auto_models["status"] == "unavailable"
    assert gateway.calls == 0

    # Once the operator allows the gateway, the stored refusal is no longer reported.
    connections.gateway_policy = gateway_policy_from_config(
        {"managed_connections": {"allowed_gateway_origins": [ORIGIN]}}
    )
    current = connections.get(connection_id, user_id="alice")
    assert current is not None and current.auto_models is None


def test_one_default_per_harness_is_allowed() -> None:
    from omnigent.managed_connections import _validate_models

    both = [
        {"id": "claude-haiku-5", "default": True, "harnesses": ["claude", "copilot"]},
        {"id": "gpt-6-luna", "default": True, "harnesses": ["codex"]},
    ]
    assert len(_validate_models(both)) == 2
    clash = [
        {**both[0], "harnesses": ["claude"]},
        {"id": "x", "default": True, "harnesses": ["claude"]},
    ]
    with pytest.raises(ManagedConnectionError, match="default for claude"):
        _validate_models(clash)
    with pytest.raises(ManagedConnectionError, match="without harnesses"):
        _validate_models([{"id": "a", "default": True}, {"id": "b", "default": True}])


def test_codex_runs_the_sessions_pick_when_the_connection_offers_it() -> None:
    models = (
        {"id": "gpt-6-luna", "default": True},
        {"id": "gpt-6-astra", "context_window": 400000},
        {"id": "claude-haiku-5"},
    )
    delivered = DeliveredConnection("c", "https://gateway.example.com/v1", KEY, models)
    assert 'model="gpt-6-astra"' in codex_config_overrides(delivered, model_pick="gpt-6-astra")
    assert "model_context_window=400000" in codex_config_overrides(
        delivered, model_pick="gpt-6-astra"
    )
    # A pick the connection does not list for Codex goes to the gateway unchanged.
    assert 'model="claude-haiku-5"' in codex_config_overrides(
        delivered, model_pick="claude-haiku-5"
    )
    assert claude_env(delivered)["ANTHROPIC_MODEL"] == "claude-haiku-5"
