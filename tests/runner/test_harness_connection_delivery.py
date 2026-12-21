"""The runner hands a routed session's harness its managed connection."""

from __future__ import annotations

import json
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest

from omnigent._fork.copilot_routes import route_model
from omnigent.inner.copilot_provider import KEY_ENV, provider_from_env
from omnigent.inner.sdk_connection_handoff import take_handoff
from omnigent.project_connections import (
    MANAGED_CONNECTION_LABEL_KEY,
    PROJECT_CONNECTION_LABEL_KEY,
    ProjectConnectionError,
)
from omnigent.runner.managed_connection_delivery import DeliveredConnection
from omnigent.runtime import launch_contributions
from omnigent.runtime.launch_contributions import note_session_labels, wrap_build_spawn_env
from tests._helpers.managed_route import forget_sessions, harness_env, prepare, routed_labels

CID = "0123456789abcdef0123456789abcdef"
KEY = "sk-fixture-1234567890"
ROUTED = {PROJECT_CONNECTION_LABEL_KEY: "copilot+isolated", MANAGED_CONNECTION_LABEL_KEY: CID}
DELIVERED = DeliveredConnection(
    CID, "https://gateway.example.com/v1", KEY, ({"id": "gateway-model", "default": True},)
)


@pytest.fixture(autouse=True)
def _clean() -> Iterator[None]:
    yield
    forget_sessions()


async def _fetch_ok(connection_id: str, **kwargs: Any) -> DeliveredConnection:
    assert connection_id == CID
    assert kwargs == {"session_id": "s1", "server_url": "http://server.example.com"}
    return DELIVERED


async def _fetch_refused(connection_id: str, **kwargs: Any) -> DeliveredConnection:
    raise ProjectConnectionError("The project's managed connection cannot be used: declined")


async def test_a_routed_session_gets_the_provider_handoff_on_every_spawn() -> None:
    note_session_labels("s1", ROUTED)
    await prepare("s1", fetch=_fetch_ok)
    for harness in ("copilot", "acp"):
        env = harness_env("s1", harness)
        route = provider_from_env(env)
        assert route is not None and route_model(route, None) == "gateway-model"
        assert env[KEY_ENV] == KEY
    # Another harness of the session never gets the key.
    assert harness_env("s1", "claude-sdk") == {}


async def test_an_unfetched_key_refuses_the_spawn_with_the_reason() -> None:
    note_session_labels("s1", ROUTED)
    # A routed session whose route was never prepared is refused too.
    with pytest.raises(ProjectConnectionError, match="was not fetched for this session"):
        harness_env("s1", "copilot")
    await prepare("s1", fetch=_fetch_refused)
    with pytest.raises(ProjectConnectionError, match="declined"):
        harness_env("s1", "copilot")
    await prepare("s1", fetch=_fetch_ok, server_url="")
    with pytest.raises(ProjectConnectionError, match="no server URL"):
        harness_env("s1", "copilot")


@pytest.mark.parametrize(
    "labels",
    [
        None,
        {},
        {PROJECT_CONNECTION_LABEL_KEY: "gemini", MANAGED_CONNECTION_LABEL_KEY: CID},
        {PROJECT_CONNECTION_LABEL_KEY: "copilot"},
    ],
)
async def test_an_unrouted_session_is_unchanged(labels: dict[str, str] | None) -> None:
    note_session_labels("s1", labels)

    async def never(*_a: object, **_k: object) -> DeliveredConnection:
        raise AssertionError("no fetch for an unrouted session")

    await prepare("s1", fetch=never)
    assert harness_env("s1", "copilot") == {}


async def test_the_spawn_env_wrapper_adds_the_handoff_and_forget_drops_it() -> None:
    note_session_labels("s1", ROUTED)
    await prepare("s1", fetch=_fetch_ok)
    build = wrap_build_spawn_env(lambda spec, harness, **kwargs: {"HARNESS_COPILOT_MODEL": "x"})
    spec = SimpleNamespace(executor=SimpleNamespace(config={}))
    assert KEY_ENV in build(spec, "copilot", session_id="s1")
    assert KEY_ENV not in build(spec, "copilot", session_id="other")
    launch_contributions.wrap_forget(lambda session_id: None)("s1")
    # The forgotten session is unrouted again.
    assert KEY_ENV not in build(spec, "copilot", session_id="s1")


def test_the_envelope_wrapper_records_the_session_labels() -> None:
    envelope = SimpleNamespace(session_id="s1", snapshot=SimpleNamespace(labels=ROUTED))
    parse = launch_contributions.wrap_parse_envelope(lambda body: envelope)
    assert parse({}) is envelope
    assert launch_contributions._sessions["s1"].labels[MANAGED_CONNECTION_LABEL_KEY] == CID
    assert launch_contributions.wrap_parse_envelope(lambda body: None)({}) is None


MODELS = (
    {"id": "gpt-5", "default": True, "families": ["codex"]},
    {"id": "openai:gpt-5-mini", "families": ["codex"]},
    {
        "id": "claude-sonnet",
        "anthropic_id": "claude-sonnet-gw",
        "default": True,
        "families": ["claude"],
    },
    {"id": "claude-haiku", "families": ["claude"]},
)
SDK_DELIVERED = DeliveredConnection(
    CID, "https://gateway.example.com/v1", KEY, MODELS, "https://gateway.example.com/anthropic"
)


async def _fetch_sdk(connection_id: str, **kwargs: Any) -> DeliveredConnection:
    return SDK_DELIVERED


def _sdk_handoff(
    family: str, harness: str, spawn_env: dict[str, str]
) -> tuple[Any, dict[str, str]]:
    env = harness_env("s1", harness, spawn_env)
    taken = take_handoff(dict(env))
    assert taken is not None and taken.family == family
    return taken, env


async def _routed(family: str, harness: str) -> None:
    note_session_labels("s1", routed_labels(family, CID))
    await prepare("s1", harness, fetch=_fetch_sdk)


async def test_a_claude_sdk_session_gets_the_claude_environment_and_a_served_model() -> None:
    await _routed("claude", "claude-sdk")
    taken, env = _sdk_handoff("claude", "claude-sdk", {"HARNESS_CLAUDE_SDK_MODEL": "claude-haiku"})
    assert taken.env["ANTHROPIC_BASE_URL"] == "https://gateway.example.com/anthropic"
    assert taken.env["ANTHROPIC_AUTH_TOKEN"] == KEY
    assert taken.env["ANTHROPIC_API_KEY"] == ""
    assert env["HARNESS_CLAUDE_SDK_MODEL"] == "claude-haiku"
    # The settings pin carries the endpoint, never the key.
    assert taken.settings_env["ANTHROPIC_BASE_URL"] == taken.env["ANTHROPIC_BASE_URL"]
    assert KEY not in json.dumps(taken.settings_env)
    for requested, expected in (
        ("haiku", "claude-haiku"),
        ("azure:claude-fable-5-2", "azure:claude-fable-5-2"),
    ):
        _, env = _sdk_handoff("claude", "claude-sdk", {"HARNESS_CLAUDE_SDK_MODEL": requested})
        assert env["HARNESS_CLAUDE_SDK_MODEL"] == expected
    # No model asked for: the connection's default.
    _, env = _sdk_handoff("claude", "claude-sdk", {})
    assert env["HARNESS_CLAUDE_SDK_MODEL"] == "claude-sonnet-gw"


async def test_a_subscription_claude_sdk_session_keeps_the_host_login() -> None:
    subscription = DeliveredConnection(
        CID, "https://gateway.example.com/v1", KEY, MODELS, auth_mode="subscription_passthrough"
    )

    async def fetch(connection_id: str, **kwargs: Any) -> DeliveredConnection:
        return subscription

    note_session_labels("s1", routed_labels("claude", CID))
    await prepare("s1", "claude-sdk", fetch=fetch)
    taken, _ = _sdk_handoff("claude", "claude-sdk", {})
    assert "ANTHROPIC_AUTH_TOKEN" not in taken.env
    assert "ANTHROPIC_API_KEY" not in taken.env
    assert "x-archestra-agent" in taken.env["ANTHROPIC_CUSTOM_HEADERS"].lower()


async def test_a_codex_sdk_session_gets_the_provider_block_and_a_served_model() -> None:
    await _routed("codex", "codex")
    taken, env = _sdk_handoff("codex", "codex", {"HARNESS_CODEX_MODEL": "gpt-5-mini"})
    assert taken.env == {"OMNIGENT_MANAGED_CONNECTION_KEY": KEY}
    provider = next(o for o in taken.config_overrides if o.startswith("model_providers."))
    assert 'env_key="OMNIGENT_MANAGED_CONNECTION_KEY"' in provider and KEY not in provider
    assert 'wire_api="responses"' in provider
    assert 'model="openai:gpt-5-mini"' in taken.config_overrides
    assert env["HARNESS_CODEX_MODEL"] == "openai:gpt-5-mini"
    for spawn_env, expected in (
        ({"HARNESS_CODEX_MODEL": "azure:claude-fable-5-2"}, "azure:claude-fable-5-2"),
        ({}, "gpt-5"),
    ):
        taken, env = _sdk_handoff("codex", "codex", spawn_env)
        assert env["HARNESS_CODEX_MODEL"] == expected
        assert f'model="{expected}"' in taken.config_overrides
        assert any('wire_api="responses"' in override for override in taken.config_overrides)


async def test_a_native_session_is_not_fetched_and_gets_no_sdk_handoff() -> None:
    note_session_labels("s1", routed_labels("claude", CID))

    async def never(*_a: object, **_k: object) -> DeliveredConnection:
        raise AssertionError("a native harness fetches its own key")

    await prepare("s1", "claude-native", fetch=never)
    assert harness_env("s1", "claude-native", {}) == {}
    # A routed Claude session never gets Copilot's or Codex's handoff.
    assert harness_env("s1", "codex", {}) == {}
    assert harness_env("s1", "copilot", {}) == {}
