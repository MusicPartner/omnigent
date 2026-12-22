"""Subscription passthrough, attribution headers and Claude suitability of managed connections."""

from __future__ import annotations

import json
import tomllib
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from omnigent._fork.copilot_routes import cli_provider_env, sdk_provider_config
from omnigent.gateway_models import PASSTHROUGH_KEY_HEADER, served_over_messages
from omnigent.inner.copilot_provider import (
    copilot_route,
    provider_from_env,
    provider_handoff_env,
)
from omnigent.managed_connections import (
    ManagedConnectionError,
    ManagedConnections,
    attribution_headers,
)
from omnigent.project_connections import ProjectConnection
from omnigent.runner.managed_connection_delivery import (
    CODEX_PROVIDER_ID,
    DeliveredConnection,
    claude_env,
    claude_settings_env,
    codex_config_overrides,
    fetch_managed_connection,
)
from omnigent.server.feature_flags import Feature, resolve_feature_flags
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
HEADERS = (("x-litellm-tags", "omnigent-project:p1"), ("x-litellm-session-id", "conv_1"))


@pytest.fixture
def service(db_uri: str) -> ManagedConnections:
    return ManagedConnections(CredentialStore(db_uri, LocalSecretCipher(b"k" * 32)))


def _create(service: ManagedConnections, **overrides: Any):
    return service.create({**BODY, **overrides}, user_id="alice", allow_shared=True)


# -- attribution headers ------------------------------------------------------


@pytest.mark.parametrize(
    ("backend", "project_id", "expected"),
    [
        (
            "litellm",
            "p1",
            {"x-litellm-session-id": "conv_1", "x-litellm-tags": "omnigent-project:p1"},
        ),
        ("litellm", None, {"x-litellm-session-id": "conv_1"}),
        ("archestra", "p1", {"X-Archestra-Session-Id": "conv_1"}),
        ("generic", "p1", {}),
    ],
)
def test_attribution_headers_carry_only_server_ids(
    backend: str, project_id: str | None, expected: dict[str, str]
) -> None:
    headers = attribution_headers(backend, project_id=project_id, session_id="conv_1")
    assert headers == expected
    # Never the agent attribution Archestra derives from the client, nor a person.
    assert not {"x-archestra-agent-id", "x-archestra-meta", "x-archestra-user-id"} & {
        name.lower() for name in headers
    }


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
    with pytest.raises(ManagedConnectionError, match="no model list to discover"):
        service.discover(created.id, user_id="alice")
    with pytest.raises(ManagedConnectionError, match="cannot be tested from the server"):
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


def _broker_service(service: ManagedConnections, *, flag: bool) -> ManagedConnections:
    service.attribution_headers_enabled = flag
    service.session_binding = lambda *a, **k: ProjectConnection("claude")  # type: ignore[method-assign]
    service.session_store = SimpleNamespace(
        get_conversation=lambda session_id: SimpleNamespace(project_id="p1", labels={})
    )
    return service


@pytest.mark.parametrize("flag", [False, True])
async def test_the_broker_returns_headers_only_when_the_feature_is_on(
    service: ManagedConnections, flag: bool
) -> None:
    created = _create(service, auth_mode="virtual_key", backend="litellm", harnesses=["claude"])
    payload = await resolve_managed_connection(
        "alice",
        store=_broker_service(service, flag=flag),
        connection_id=created.id,
        session_id="conv_1",
        host_id="h1",
    )
    assert payload is not None and payload["auth_mode"] == "virtual_key"
    if flag:
        assert payload["headers"] == {
            "x-litellm-session-id": "conv_1",
            "x-litellm-tags": "omnigent-project:p1",
        }
    else:
        assert "headers" not in payload


def test_the_feature_is_off_by_default_and_hidden_from_the_frontend() -> None:
    flags = resolve_feature_flags({})
    assert not flags.enabled(Feature.CONNECTION_ATTRIBUTION_HEADERS)
    assert "connection_attribution_headers" not in flags.frontend_dict()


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
    connection = _delivered(auth_mode="subscription_passthrough", headers=HEADERS)
    env = claude_env(connection)
    assert env["ANTHROPIC_BASE_URL"] == "https://gateway.example.com/v1/anthropic"
    assert "ANTHROPIC_AUTH_TOKEN" not in env and "ANTHROPIC_API_KEY" not in env
    assert env["ANTHROPIC_CUSTOM_HEADERS"].splitlines() == [
        "X-Archestra-Agent-Id: anthropic_claude_code",
        f"{PASSTHROUGH_KEY_HEADER}: {KEY}",
        "x-litellm-tags: omnigent-project:p1",
        "x-litellm-session-id: conv_1",
    ]
    # No model list: Claude Code keeps its own default.
    assert "ANTHROPIC_MODEL" not in env


def test_the_settings_pin_keeps_the_headers_and_still_pins_the_endpoint() -> None:
    connection = _delivered(auth_mode="subscription_passthrough", headers=HEADERS)
    pinned = claude_settings_env(connection)
    assert pinned["ANTHROPIC_CUSTOM_HEADERS"] == claude_env(connection)["ANTHROPIC_CUSTOM_HEADERS"]
    assert pinned["ANTHROPIC_BASE_URL"] == "https://gateway.example.com/v1/anthropic"
    assert pinned["CLAUDE_CODE_USE_BEDROCK"] == "0"
    assert "ANTHROPIC_AUTH_TOKEN" not in pinned


def test_a_key_connection_pins_only_attribution_headers_never_its_key() -> None:
    plain = _delivered()
    assert claude_settings_env(plain)["ANTHROPIC_CUSTOM_HEADERS"] == ""
    assert "ANTHROPIC_CUSTOM_HEADERS" not in claude_env(plain)
    attributed = _delivered(headers=HEADERS)
    pinned = claude_settings_env(attributed)
    assert KEY not in json.dumps(pinned)
    assert pinned["ANTHROPIC_CUSTOM_HEADERS"].splitlines() == [
        "x-litellm-tags: omnigent-project:p1",
        "x-litellm-session-id: conv_1",
    ]
    assert claude_env(attributed)["ANTHROPIC_AUTH_TOKEN"] == KEY


def test_codex_provider_block_carries_http_headers() -> None:
    overrides = codex_config_overrides(_delivered(headers=HEADERS))
    block = next(o for o in overrides if o.startswith(f"model_providers.{CODEX_PROVIDER_ID}="))
    provider = tomllib.loads("p=" + block.partition("=")[2])["p"]
    assert provider["http_headers"] == dict(HEADERS) and provider["wire_api"] == "responses"
    plain = next(
        o
        for o in codex_config_overrides(_delivered())
        if o.startswith(f"model_providers.{CODEX_PROVIDER_ID}=")
    )
    assert "http_headers" not in plain


async def test_fetch_keeps_only_safe_headers_and_a_known_auth_mode() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "connected": True,
                "base_url": "https://gateway.example.com",
                "api_key": KEY,
                "auth_mode": "subscription_passthrough",
                "headers": {
                    "x-litellm-tags": "omnigent-project:p1",
                    "X-Evil": "a\nAuthorization: Bearer x",
                    "bad name": "v",
                    "x-quote": 'a"b',
                    "x-number": 5,
                },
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
    assert fetched.headers == (("x-litellm-tags", "omnigent-project:p1"),)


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


@pytest.mark.parametrize("flag", [False, True])
def test_the_server_seam_sets_the_reporting_headers_flag(
    flag: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from fastapi import FastAPI

    from omnigent._fork import project_connection_launch
    from omnigent._fork.central_settings.state import CentralSettings
    from omnigent._fork.server_app import ForkServer
    from omnigent.server.feature_flags import Feature

    monkeypatch.setattr(project_connection_launch, "_server_enabled", None)
    store = SimpleNamespace(attribution_headers_enabled=None)
    flags = SimpleNamespace(
        enabled=lambda feature: flag and feature == Feature.CONNECTION_ATTRIBUTION_HEADERS
    )
    fork_server = ForkServer(
        {},
        flags,  # type: ignore[arg-type]
        None,
        CentralSettings(store=None, feature_enabled=flags.enabled, pins={}),
    )
    app = FastAPI()
    fork_server.install(
        app,
        project_store=None,
        conversation_store=SimpleNamespace(),  # type: ignore[arg-type]
        auth_provider=None,
        host_registry=SimpleNamespace(),  # type: ignore[arg-type]
        host_store=None,
        managed_connections=store,  # type: ignore[arg-type]
        runner_router=SimpleNamespace(),  # type: ignore[arg-type]
    )
    assert store.attribution_headers_enabled is flag
    assert app.state.managed_connections_store is store
