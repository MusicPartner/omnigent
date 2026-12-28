"""Subscription passthrough, its headers and Claude suitability of managed connections."""

from __future__ import annotations

import json
import tomllib
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from omnigent._fork.copilot_routes import cli_provider_env, sdk_provider_config
from omnigent.gateway_models import (
    ARCHESTRA_CODEX_AGENT,
    PASSTHROUGH_KEY_HEADER,
    served_over_messages,
)
from omnigent.inner.copilot_provider import (
    copilot_route,
    provider_from_env,
    provider_handoff_env,
)
from omnigent.managed_connections import ManagedConnectionError, ManagedConnections
from omnigent.project_connections import ProjectConnection
from omnigent.runner.managed_connection_delivery import (
    CODEX_PROVIDER_ID,
    DeliveredConnection,
    claude_env,
    claude_settings_env,
    codex_config_overrides,
    fetch_managed_connection,
)
from omnigent.server.managed_connection_broker import resolve_managed_connection
from omnigent.stores.credential_store.local_cipher import LocalSecretCipher
from omnigent.stores.credential_store.sqlalchemy_store import CredentialStore

KEY = "pk-passthrough-1234567890"
BODY = {
    "name": "Mine",
    "gateway_url": "https://gateway.example.com",
    "backend": "archestra",
    "api_key": KEY,
    "auth_mode": "subscription_passthrough",
}
HEADERS = (("X-Example-Agent-Id", "copilot"), ("X-Example-Key", "made-up"))


@pytest.fixture
def service(db_uri: str) -> ManagedConnections:
    return ManagedConnections(CredentialStore(db_uri, LocalSecretCipher(b"k" * 32)))


def _create(service: ManagedConnections, **overrides: Any):
    return service.create({**BODY, **overrides}, user_id="alice", allow_shared=True)


# -- auth mode ----------------------------------------------------------------


def test_a_subscription_connection_is_personal_archestra_for_claude_only(
    service: ManagedConnections,
) -> None:
    created = _create(service)
    assert created.passthrough_families == created.harnesses == ("claude",)
    assert created.to_response()["auth_mode"] == "subscription_passthrough"
    assert KEY not in repr(created.to_response())
    # The key such a request names is the passthrough key, not an inference key.
    secrets = service.secrets(created.id, user_id="alice")
    assert secrets is not None and (secrets.passthrough_key, secrets.api_key) == (KEY, "")
    for bad in (
        {"shared": True},
        {"backend": "litellm"},
        {"harnesses": ["claude", "codex"]},
        {"auth_mode": "oauth"},
    ):
        with pytest.raises(ManagedConnectionError):
            _create(service, **bad)


def test_the_auth_mode_can_change_back_but_not_onto_an_unfit_connection(
    service: ManagedConnections,
) -> None:
    plain = _create(service, auth_mode="virtual_key", harnesses=["claude", "codex"])
    assert plain.passthrough_families == ()
    with pytest.raises(ManagedConnectionError, match="Claude only"):
        service.update(
            plain.id,
            {"auth_mode": "subscription_passthrough", "harnesses": ["claude", "codex"]},
            user_id="alice",
            is_admin=False,
        )
    # The stored inference key is never taken as the passthrough key.
    with pytest.raises(ManagedConnectionError, match="passthrough_key is required"):
        service.update(
            plain.id, {"auth_mode": "subscription_passthrough"}, user_id="alice", is_admin=False
        )
    switched = service.update(
        plain.id,
        {"auth_mode": "subscription_passthrough", "api_key": "pk-other-1234567890abcd"},
        user_id="alice",
        is_admin=False,
    )
    assert switched is not None and switched.harnesses == ("claude",)
    assert switched.passthrough_families == ("claude",)
    back = service.update(plain.id, {"auth_mode": "virtual_key"}, user_id="alice", is_admin=False)
    assert back is not None and back.passthrough_families == ()
    assert back.to_response()["auth_mode"] == "virtual_key"


def test_a_subscription_connection_has_nothing_to_discover_or_test_server_side(
    service: ManagedConnections,
) -> None:
    created = _create(service)
    assert created.unserved_families(created.models) == []
    with pytest.raises(ManagedConnectionError, match="can't look up models"):
        service.discover(created.id, user_id="alice")
    with pytest.raises(ManagedConnectionError, match="can't be tested here"):
        service.run_model_test(created.id, "claude-haiku-5-5", "messages", user_id="alice")
    filled = service.fill_auto_models(created.id, user_id="alice")
    assert filled is not None and filled.models == () and filled.auto_models is None


# -- Claude suitability (gap) ------------------------------------------------


@pytest.mark.parametrize(
    ("backend", "model_id", "served"),
    [
        ("archestra", "anthropic:claude-haiku-5-5", True),
        ("archestra", "github-copilot:claude-x", False),
        ("archestra", "claude-x", True),
        ("litellm", "github-copilot:claude-x", True),
    ],
)
def test_served_over_messages(backend: str, model_id: str, served: bool) -> None:
    assert served_over_messages(backend, model_id) is served


def test_an_untagged_archestra_model_is_offered_to_claude_only_when_served_over_messages(
    service: ManagedConnections,
) -> None:
    created = service.create(
        {
            "name": "A",
            "gateway_url": "https://gateway.example.com",
            "backend": "archestra",
            "api_key": KEY,
            "models": ["github-copilot:claude-x", "anthropic:claude-haiku-5-5"],
        },
        user_id="alice",
        allow_shared=False,
    )
    by_id = {m["id"]: m for m in created.delivered_models()}
    assert by_id["github-copilot:claude-x"]["harnesses"] == ["copilot"]
    assert "harnesses" not in by_id["anthropic:claude-haiku-5-5"]
    from omnigent.gateway_models import models_for_family

    assert [m["id"] for m in models_for_family(created.models, "claude")] == [
        "anthropic:claude-haiku-5-5"
    ]
    # A LiteLLM connection serves any id over Messages, so nothing is narrowed.
    litellm = service.create(
        {**BODY, "auth_mode": "virtual_key", "backend": "litellm", "models": ["team/claude-x"]},
        user_id="alice",
        allow_shared=False,
    )
    assert litellm.models == ({"id": "team/claude-x"},)


# -- broker -------------------------------------------------------------------


def _broker_service(service: ManagedConnections) -> ManagedConnections:
    service.session_binding = lambda *a, **k: ProjectConnection("claude")  # type: ignore[method-assign]
    service.session_store = SimpleNamespace(
        get_conversation=lambda session_id: SimpleNamespace(project_id="p1", labels={})
    )
    return service


async def test_the_broker_names_the_key_mode_and_no_headers(service: ManagedConnections) -> None:
    created = _create(service, auth_mode="virtual_key", backend="litellm", harnesses=["claude"])
    payload = await resolve_managed_connection(
        "alice",
        store=_broker_service(service),
        connection_id=created.id,
        session_id="conv_1",
        host_id="h1",
    )
    assert payload is not None and payload["auth_mode"] == "virtual_key"
    assert "headers" not in payload


# -- runner delivery ----------------------------------------------------------


def _delivered(**kwargs: Any) -> DeliveredConnection:
    return DeliveredConnection(
        "c" * 32,
        "https://gateway.example.com/v1/model-router",
        KEY,
        kwargs.pop("models", ()),
        "https://gateway.example.com/v1/anthropic",
        **kwargs,
    )


def test_subscription_claude_env_delivers_no_token_and_the_passthrough_header() -> None:
    connection = _delivered(auth_mode="subscription_passthrough")
    env = claude_env(connection)
    assert env["ANTHROPIC_BASE_URL"] == "https://gateway.example.com/v1/anthropic"
    assert "ANTHROPIC_AUTH_TOKEN" not in env and "ANTHROPIC_API_KEY" not in env
    assert env["ANTHROPIC_CUSTOM_HEADERS"].splitlines() == [
        "X-Archestra-Agent-Id: anthropic_claude_code",
        f"{PASSTHROUGH_KEY_HEADER}: {KEY}",
    ]
    # No model list: Claude Code keeps its own default.
    assert "ANTHROPIC_MODEL" not in env


def test_the_settings_pin_keeps_the_headers_and_still_pins_the_endpoint() -> None:
    connection = _delivered(auth_mode="subscription_passthrough")
    pinned = claude_settings_env(connection)
    assert pinned["ANTHROPIC_CUSTOM_HEADERS"] == claude_env(connection)["ANTHROPIC_CUSTOM_HEADERS"]
    assert pinned["ANTHROPIC_BASE_URL"] == "https://gateway.example.com/v1/anthropic"
    assert pinned["CLAUDE_CODE_USE_BEDROCK"] == "0"
    assert pinned["ANTHROPIC_AUTH_TOKEN"] == ""  # none in a settings file replaces the login


def test_a_key_connection_sends_no_headers_and_never_pins_its_key() -> None:
    plain = _delivered()
    pinned = claude_settings_env(plain)
    assert pinned["ANTHROPIC_CUSTOM_HEADERS"] == ""
    assert KEY not in json.dumps(pinned)
    env = claude_env(plain)
    assert "ANTHROPIC_CUSTOM_HEADERS" not in env
    assert env["ANTHROPIC_AUTH_TOKEN"] == KEY


@pytest.mark.parametrize("own_login", [False, True])
def test_codex_names_its_client_to_the_gateway_only_on_its_own_login(own_login: bool) -> None:
    connection = _delivered(
        auth_mode="subscription_passthrough" if own_login else "virtual_key",
        openai_base_url="https://gateway.example.com/v1/openai",
    )
    overrides = codex_config_overrides(connection)
    block = next(o for o in overrides if o.startswith(f"model_providers.{CODEX_PROVIDER_ID}="))
    provider = tomllib.loads("p=" + block.partition("=")[2])["p"]
    assert provider["wire_api"] == "responses"
    assert provider.get("http_headers") == (dict([ARCHESTRA_CODEX_AGENT]) if own_login else None)
    assert ("env_key" in provider) is not own_login


async def test_fetch_ignores_the_headers_an_older_server_sends() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "connected": True,
                "base_url": "https://gateway.example.com",
                "api_key": KEY,
                "auth_mode": "subscription_passthrough",
                "headers": {"X-Evil": "a\nAuthorization: Bearer x"},
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        fetched = await fetch_managed_connection(
            "c" * 32,
            session_id="conv_1",
            server_url="https://omnigent.example.com",
            client=client,
            environ={"OMNIGENT_HOST_ID": "h", "OMNIGENT_HOST_TOKEN": "t"},
        )
    assert fetched.subscription
    assert "Evil" not in repr(fetched) + claude_env(fetched)["ANTHROPIC_CUSTOM_HEADERS"]


# -- Copilot ------------------------------------------------------------------


def test_copilot_provider_headers_reach_the_sdk_and_the_cli() -> None:
    base_url = "https://gateway.example.com/v1"
    route = provider_from_env(provider_handoff_env(copilot_route(base_url, KEY, (), HEADERS)))
    assert route is not None and route.headers == HEADERS
    assert sdk_provider_config(route, None)["headers"] == dict(HEADERS)
    assert cli_provider_env(route, None)["COPILOT_PROVIDER_HEADERS"].split("\n") == [
        f"{name}: {value}" for name, value in HEADERS
    ]
    bare = copilot_route(base_url, KEY, ())
    assert "headers" not in sdk_provider_config(bare, None)
    assert "COPILOT_PROVIDER_HEADERS" not in cli_provider_env(bare, None)
    assert "headers" not in json.loads(provider_handoff_env(bare)["OMNIGENT_COPILOT_PROVIDER"])
