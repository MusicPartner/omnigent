"""A managed connection as the Copilot SDK provider and the Copilot CLI environment."""

from __future__ import annotations

import json
import os
from types import SimpleNamespace

import pytest

from omnigent.inner import copilot_provider
from omnigent.inner.copilot_executor import CopilotExecutor, CopilotGatewayConfig
from omnigent.inner.copilot_provider import (
    KEY_ENV,
    PROVIDER_ENV,
    CopilotProvider,
    CopilotProviderError,
    cli_provider_env,
    provider_from_env,
    provider_handoff_env,
    sdk_provider_config,
    take_provider,
)
from tests.inner.test_copilot_executor import _install_fake_copilot, _user

KEY = "sk-fixture-1234567890"
BASE_URL = "https://gateway.example.com/v1"
MODELS = (
    {"id": "small", "wire_api": "chat"},
    {"id": "large", "default": True, "wire_api": "responses", "context_window": 200000},
)


def _handoff() -> dict[str, str]:
    return provider_handoff_env(BASE_URL, KEY, MODELS)


def test_the_handoff_round_trips_and_keeps_the_key_out_of_repr() -> None:
    provider = provider_from_env(_handoff())
    assert provider == CopilotProvider(BASE_URL, KEY, MODELS)
    assert KEY not in repr(provider)
    assert KEY not in _handoff()[PROVIDER_ENV]


def test_an_unrouted_session_has_no_provider() -> None:
    assert provider_from_env({}) is None


@pytest.mark.parametrize(
    "environ",
    [
        {PROVIDER_ENV: json.dumps({"base_url": BASE_URL})},
        {PROVIDER_ENV: "not json", KEY_ENV: KEY},
        {PROVIDER_ENV: json.dumps({"models": []}), KEY_ENV: KEY},
    ],
)
def test_an_incomplete_handoff_refuses_instead_of_using_the_copilot_sign_in(
    environ: dict[str, str],
) -> None:
    with pytest.raises(CopilotProviderError):
        provider_from_env(environ)


def test_the_model_falls_back_to_the_connection_default() -> None:
    provider = CopilotProvider(BASE_URL, KEY, MODELS)
    assert provider.model("small") == "small"
    assert provider.model("claude-haiku-4.5") == "large"
    assert provider.model(None) == "large"
    assert CopilotProvider(BASE_URL, KEY, ({"id": "only"},)).model(None) == "only"
    assert CopilotProvider(BASE_URL, KEY).model("any") == "any"


def test_the_sdk_provider_config_follows_the_model() -> None:
    provider = CopilotProvider(BASE_URL, KEY, MODELS)
    assert sdk_provider_config(provider, "large") == {
        "type": "openai",
        "base_url": BASE_URL,
        "api_key": KEY,
        "wire_api": "responses",
        "max_prompt_tokens": 200000,
    }
    assert sdk_provider_config(provider, "small")["wire_api"] == "completions"
    assert "max_prompt_tokens" not in sdk_provider_config(provider, "small")


def test_the_cli_environment_names_the_gateway_and_model() -> None:
    env = cli_provider_env(CopilotProvider(BASE_URL, KEY, MODELS), "large")
    assert env == {
        "COPILOT_PROVIDER_TYPE": "openai",
        "COPILOT_PROVIDER_BASE_URL": BASE_URL,
        "COPILOT_PROVIDER_API_KEY": KEY,
        "COPILOT_PROVIDER_WIRE_API": "responses",
        "COPILOT_MODEL": "large",
        "COPILOT_PROVIDER_MAX_PROMPT_TOKENS": "200000",
    }


def test_taking_the_provider_removes_the_whole_handoff_from_the_environment() -> None:
    # The headers can carry a passthrough key; the SDK hands its environment to its tools.
    environ = _handoff()
    assert take_provider(environ) is not None
    assert KEY_ENV not in environ and PROVIDER_ENV not in environ


async def test_a_routed_copilot_sdk_session_runs_on_the_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = _install_fake_copilot(monkeypatch, [[]])
    for name, value in _handoff().items():
        monkeypatch.setenv(name, value)
    build = copilot_provider.wrap_build_copilot_executor(
        lambda: CopilotExecutor(github_token="fixture-token", model="claude-haiku-4.5")
    )
    executor = build()
    assert KEY_ENV not in os.environ
    _ = [event async for event in executor.run_turn([_user("hi", "conv1")], [], "")]
    (kwargs,) = state["create_kwargs"]
    # The catalog model is not on the connection, so its default runs, as ``provider/id``.
    assert kwargs["model"] == "omnigent/large"
    (named,) = kwargs["inference"]["providers"]
    assert named["base_url"] == BASE_URL
    assert named["api_key"] == KEY
    assert kwargs["inference"]["default_provider"] == named["name"]
    assert kwargs["github"] == {"capi": {"enabled": False}}


async def test_an_unrouted_copilot_sdk_session_has_no_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = _install_fake_copilot(monkeypatch, [[]])
    monkeypatch.delenv(PROVIDER_ENV, raising=False)
    executor = copilot_provider.wrap_build_copilot_executor(
        lambda: CopilotExecutor(github_token="fixture-token", model="gpt-5-mini")
    )()
    _ = [event async for event in executor.run_turn([_user("hi", "conv1")], [], "")]
    (kwargs,) = state["create_kwargs"]
    assert "providers" not in kwargs["inference"]
    assert kwargs["model"] == "gpt-5-mini"


def test_a_managed_connection_clears_the_gateway_flag_before_the_executor_is_built(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name, value in _handoff().items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("HARNESS_COPILOT_GATEWAY", "true")
    seen: list[str | None] = []

    def build() -> SimpleNamespace:
        seen.append(os.environ.get("HARNESS_COPILOT_GATEWAY"))
        return SimpleNamespace(_model_override=None)

    copilot_provider.wrap_build_copilot_executor(build)()
    assert seen == [""]


def test_a_session_without_a_connection_keeps_the_gateway_flag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(PROVIDER_ENV, raising=False)
    monkeypatch.setenv("HARNESS_COPILOT_GATEWAY", "true")
    seen: list[str | None] = []

    def build() -> SimpleNamespace:
        seen.append(os.environ.get("HARNESS_COPILOT_GATEWAY"))
        return SimpleNamespace(_model_override=None)

    copilot_provider.wrap_build_copilot_executor(build)()
    assert seen == ["true"]


async def test_a_managed_provider_wins_over_a_gateway_in_the_executor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = _install_fake_copilot(monkeypatch, [[]])
    minted: list[str] = []

    async def _mint(command: str) -> str:
        minted.append(command)
        return "gateway-token"

    monkeypatch.setattr("omnigent.inner.copilot_executor._mint_gateway_token", _mint)
    for name, value in _handoff().items():
        monkeypatch.setenv(name, value)
    gateway = CopilotGatewayConfig(host="https://workspace.example.com", auth_command="mint")
    executor = copilot_provider.wrap_build_copilot_executor(
        lambda: CopilotExecutor(model="claude-haiku-4.5", gateway=gateway)
    )()
    _ = [event async for event in executor.run_turn([_user("hi", "conv1")], [], "")]
    (kwargs,) = state["create_kwargs"]
    assert minted == []
    (named,) = kwargs["inference"]["providers"]
    assert named["base_url"] == BASE_URL
    assert kwargs["model"] == "omnigent/large"


def _acp(command: str, inherited: dict[str, str]) -> dict[str, str]:
    build = copilot_provider.wrap_acp_spawn_env(lambda self: dict(inherited))
    return build(SimpleNamespace(_config=SimpleNamespace(command=command)))


def test_a_routed_copilot_cli_agent_gets_the_provider_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name, value in _handoff().items():
        monkeypatch.setenv(name, value)
    inherited = {
        "PATH": "/bin",
        "COPILOT_PROVIDER_BEARER_TOKEN": "other",
        "COPILOT_PROVIDERS_CONFIG": "/home/user/providers.json",
    }
    env = _acp("copilot --acp", inherited)
    assert env["PATH"] == "/bin"
    assert env["COPILOT_PROVIDER_BASE_URL"] == BASE_URL
    assert env["COPILOT_PROVIDER_API_KEY"] == KEY
    assert env["COPILOT_MODEL"] == "large"
    # A provider the user configured elsewhere cannot take precedence over the connection.
    assert "COPILOT_PROVIDER_BEARER_TOKEN" not in env
    assert "COPILOT_PROVIDERS_CONFIG" not in env
    # Other ACP agents never see the connection.
    assert _acp("other-agent acp", {"PATH": "/bin"}) == {"PATH": "/bin"}


def test_a_routed_copilot_cli_agent_drops_other_spellings_on_windows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnigent.inner import secret_env

    monkeypatch.setattr(secret_env, "IS_WINDOWS", True)
    for name, value in _handoff().items():
        monkeypatch.setenv(name, value)
    inherited = {
        "Copilot_Provider_Api_Key": "other",
        "copilot_providers_config": "/home/user/providers.json",
    }
    env = _acp("copilot --acp", inherited)
    assert [key for key in env if key.upper() == "COPILOT_PROVIDER_API_KEY"] == [
        "COPILOT_PROVIDER_API_KEY"
    ]
    assert env["COPILOT_PROVIDER_API_KEY"] == KEY
    assert not [key for key in env if key.upper() == "COPILOT_PROVIDERS_CONFIG"]


def test_an_unrouted_copilot_cli_agent_is_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(PROVIDER_ENV, raising=False)
    assert _acp("copilot --acp", {"PATH": "/bin"}) == {"PATH": "/bin"}


def test_the_model_matches_the_connection_under_another_spelling(
    caplog: pytest.LogCaptureFixture,
) -> None:
    provider = copilot_provider.CopilotProvider(
        "https://gateway.example.test/v1",
        "key",
        (
            {"id": "github-copilot:claude-haiku-5-5", "default": True},
            {"id": "github-copilot:claude-sonnet-5-5"},
        ),
    )
    assert provider.model("claude-sonnet-5-5") == "github-copilot:claude-sonnet-5-5"
    assert provider.model("sonnet") == "github-copilot:claude-sonnet-5-5"
    assert provider.model("github-copilot:claude-sonnet-5-5") == "github-copilot:claude-sonnet-5-5"
    assert not caplog.records
    with caplog.at_level("WARNING"):
        assert provider.model("gpt-9") == "github-copilot:claude-haiku-5-5"
    assert "'gpt-9' is not offered" in caplog.text
