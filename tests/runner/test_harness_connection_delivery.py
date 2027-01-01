"""The runner hands a routed session's harness its managed connection."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import uuid
from collections.abc import AsyncIterator, Callable, Iterator
from dataclasses import replace
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
import yaml

from omnigent._fork import project_connection_runner
from omnigent._fork.copilot_routes import route_model
from omnigent.errors import OmnigentError
from omnigent.inner import sdk_connection_handoff
from omnigent.inner.claude_sdk_executor import ClaudeSDKExecutor
from omnigent.inner.codex_executor import CodexExecutor
from omnigent.inner.codex_harness import _codex_route
from omnigent.inner.copilot_provider import KEY_ENV, PROVIDER_ENV, provider_from_env
from omnigent.inner.executor import ExecutorConfig, TurnComplete
from omnigent.inner.sdk_connection_handoff import (
    HANDOFF_ENV,
    take_handoff,
    wrap_build_claude_sdk_executor,
    wrap_build_codex_executor,
)
from omnigent.project_connections import (
    ENFORCED_FAMILIES_LABEL_KEY,
    MANAGED_CONNECTION_LABEL_KEY,
    PROJECT_CONNECTION_LABEL_KEY,
    ProjectConnectionError,
)
from omnigent.runner import app as runner_app
from omnigent.runner import harness_connection
from omnigent.runner.background_titles import background_title_model
from omnigent.runner.identity import RUNNER_TUNNEL_BINDING_TOKEN_ENV_VAR
from omnigent.runner.managed_connection_delivery import (
    DeliveredConnection,
    fetch_managed_connection,
)
from omnigent.runner.resource_registry import SessionResourceRegistry
from omnigent.runtime import launch_contributions
from omnigent.runtime.harnesses import _HARNESS_MODULES
from omnigent.runtime.harnesses.process_manager import HarnessProcessManager
from omnigent.runtime.launch_contributions import (
    note_session_labels,
    worker_start_env,
    wrap_build_spawn_env,
)
from omnigent.spec.types import AgentSpec, ApiKeyAuth, ExecutorSpec, ProviderAuth
from tests._helpers.managed_route import (
    forget_sessions,
    harness_env,
    prepare,
    route_session,
    routed_labels,
)
from tests._helpers.mcp_disabled_servers import isolate_claude_settings
from tests._helpers.providers import isolate_provider_resolution
from tests.budgets import budget
from tests.inner.test_claude_sdk_executor import _turn_options
from tests.runner.conftest import _FakeProcessManager, _runner_client, _ScriptedHarnessClient
from tests.runner.helpers import NullServerClient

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
    raise ProjectConnectionError("The project's connection can't be used: declined")


async def test_a_routed_session_gets_the_provider_handoff_on_every_spawn() -> None:
    note_session_labels("s1", ROUTED)
    await prepare("s1", fetch=_fetch_ok)
    for harness in ("copilot", "acp"):
        env = harness_env("s1", harness)
        route = provider_from_env(env)
        assert route is not None and route_model(route, None) == "gateway-model"
        assert env[KEY_ENV] == KEY


@pytest.mark.parametrize(
    ("spawn_env", "expected"),
    [(None, ""), ({"HARNESS_ACP_MODEL": "gateway-model"}, "gateway-model")],
    ids=["inherited-from-the-host", "chosen-for-the-session"],
)
def test_a_routed_acp_agent_gets_only_a_chosen_model(
    spawn_env: dict[str, str] | None, expected: str
) -> None:
    """A host's own ``HARNESS_ACP_MODEL`` never names a model to the gateway."""
    route_session("s1", "copilot", CID, DELIVERED)
    env = {"HARNESS_ACP_MODEL": "host-model", **(spawn_env or {})}
    env.update(harness_env("s1", "acp", spawn_env))
    assert env["HARNESS_ACP_MODEL"] == expected


async def test_an_unfetched_key_refuses_the_spawn_with_the_reason() -> None:
    note_session_labels("s1", ROUTED)
    # A routed session whose route was never prepared is refused too.
    with pytest.raises(ProjectConnectionError, match="could not be read for this session"):
        harness_env("s1", "copilot")
    await prepare("s1", fetch=_fetch_refused)
    with pytest.raises(ProjectConnectionError, match="declined"):
        harness_env("s1", "copilot")
    await prepare("s1", fetch=_fetch_ok, server_url="")
    with pytest.raises(ProjectConnectionError, match="not connected to a server"):
        harness_env("s1", "copilot")


async def test_an_unexpected_fetch_failure_refuses_the_spawn_without_its_text(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def broken(*_args: Any, **_kwargs: Any) -> Any:
        raise ValueError("bad header: sekrit")

    note_session_labels("s1", ROUTED)
    await prepare("s1", fetch=broken)
    with pytest.raises(ProjectConnectionError, match="could not be read for this session"):
        harness_env("s1", "copilot")
    assert "ValueError" in caplog.text and "sekrit" not in caplog.text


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


@pytest.mark.usefixtures("host_config")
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


OPTIONAL = replace(SDK_DELIVERED, enforced=False)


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
    assert taken.codex_project_catalog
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


async def _codex_turn_model(config: ExecutorConfig) -> str | None:
    """The model a Codex SDK worker asks its app-server for in one turn."""
    asked: list[str | None] = []

    async def run_turn(*, model: str | None, **_kwargs: Any) -> AsyncIterator[Any]:
        asked.append(model)
        yield TurnComplete(response="done")

    build = wrap_build_codex_executor(
        lambda: CodexExecutor(
            codex_path="codex",
            model=os.environ.get("HARNESS_CODEX_MODEL"),
            model_provider_override=_codex_route(os.environ).model_provider,
            app_session_factory=lambda **_kwargs: SimpleNamespace(run_turn=run_turn),
        )
    )
    messages = [{"role": "user", "content": "hi", "session_id": "s1"}]
    async for _event in build().run_turn(messages, [], "", config):
        pass
    return asked[0]


async def _claude_turn_model(config: ExecutorConfig) -> str | None:
    """The model a Claude SDK worker starts the CLI with in one turn."""
    build = wrap_build_claude_sdk_executor(
        lambda: ClaudeSDKExecutor(model=os.environ.get("HARNESS_CLAUDE_SDK_MODEL"))
    )
    return (await _turn_options(build(), config)).model


CODEX_PICKS = {"gpt-5-mini": "openai:gpt-5-mini", "openai:gpt-5": "gpt-5"}
OWN_LOGIN_CODEX_PICKS = {"openai:gpt-5-mini": "gpt-5-mini", "openai:gpt-5": "gpt-5"}
CLAUDE_PICKS = {
    "haiku": "claude-haiku",
    "sonnet[1m]": "claude-sonnet-gw[1m]",
    "claude-sonnet": "claude-sonnet-gw",
}


@pytest.mark.parametrize(
    ("harness", "auth_mode", "picks"),
    [
        ("codex", "virtual_key", CODEX_PICKS),
        ("codex", "subscription_passthrough", OWN_LOGIN_CODEX_PICKS),
        ("claude-sdk", "virtual_key", CLAUDE_PICKS),
        ("claude-sdk", "subscription_passthrough", CLAUDE_PICKS),
    ],
)
async def test_an_sdk_turn_asks_for_the_connections_name_of_the_picked_model(
    harness: str,
    auth_mode: str,
    picks: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    isolate_claude_settings(monkeypatch, tmp_path)
    route_session("s1", FAMILY_OF[harness], CID, _on_key(auth_mode))
    turn = partial(_worker_turn_model, monkeypatch, harness)
    # The first turn on a pick, then a switch: the runner starts a new worker for each model.
    assert {pick: await turn(pick, pick) for pick in picks} == picks
    # The last pick names the connection's default, so a worker without a pick is kept for it.
    pick, served = list(picks.items())[-1]
    assert await turn(None, pick) == served
    assert await turn(None, None) == served
    # A pick the connection does not list goes out as typed.
    assert await turn("other", "other") == "other"


def _on_key(auth_mode: str, *listed: dict[str, Any]) -> DeliveredConnection:
    return replace(
        SDK_DELIVERED,
        models=(*MODELS, *listed),
        auth_mode=auth_mode,
        openai_base_url="https://gateway.example.com/openai",
    )


async def _worker_turn_model(
    monkeypatch: pytest.MonkeyPatch, harness: str, pick: str | None, turn_pick: str | None
) -> str | None:
    """The model of a turn that names *turn_pick* in a worker that was started for *pick*."""
    monkeypatch.setattr(sdk_connection_handoff, "_pinned_settings_env", {})
    # A ChatGPT login as the host's Codex setup pins Codex's own provider.
    built = {"HARNESS_CODEX_MODEL_PROVIDER": "openai"} if harness == "codex" else {}
    if pick:
        built[f"HARNESS_{harness.upper().replace('-', '_')}_MODEL"] = pick
    environ = {**os.environ, **built, **harness_env("s1", harness, built)}
    monkeypatch.setattr(os, "environ", environ)
    turn_model = _codex_turn_model if harness == "codex" else _claude_turn_model
    return await turn_model(ExecutorConfig(model=turn_pick))


@pytest.mark.parametrize("auth_mode", ["virtual_key", "subscription_passthrough"])
@pytest.mark.parametrize("harness", ["codex", "claude-sdk"])
async def test_a_background_title_runs_on_its_own_cheap_model_when_the_connection_lists_it(
    harness: str, auth_mode: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    isolate_claude_settings(monkeypatch, tmp_path)
    title_model = background_title_model(harness)
    assert title_model is not None
    family = FAMILY_OF[harness]
    listed = f"openai:{title_model}" if harness == "codex" else f"claude-{title_model}"
    bare = harness == "codex" and auth_mode == "subscription_passthrough"
    session_model = {"codex": "gpt-5", "claude-sdk": "claude-sonnet-gw"}[harness]

    route_session("s1", family, CID, _on_key(auth_mode, {"id": listed, "harnesses": [family]}))
    cheap = await _worker_turn_model(monkeypatch, harness, None, title_model)
    assert cheap == (title_model if bare else listed)
    # Not listed: the session's own model, which the connection serves.
    unlisted = replace(_on_key(auth_mode), models=(MODELS[0], MODELS[2]))
    route_session("s1", family, CID, unlisted)
    assert await _worker_turn_model(monkeypatch, harness, None, title_model) == session_model
    # A connection without a list, like one on the person's own login, takes the name as it is.
    route_session("s1", family, CID, replace(_on_key(auth_mode), models=()))
    assert await _worker_turn_model(monkeypatch, harness, "picked", title_model) == title_model


async def test_a_native_session_is_not_fetched_and_gets_no_sdk_handoff() -> None:
    note_session_labels("s1", routed_labels("claude", CID))

    async def never(*_a: object, **_k: object) -> DeliveredConnection:
        raise AssertionError("a native harness fetches its own key")

    await prepare("s1", "claude-native", fetch=never)
    assert harness_env("s1", "claude-native", {}) == {}


@pytest.mark.parametrize(
    ("family", "harness"),
    [
        ("copilot", "claude-sdk"),
        ("claude", "codex"),
        ("claude", "copilot"),
        ("claude", "acp"),
        ("codex", "pi"),
    ],
)
async def test_a_routed_session_does_not_start_on_a_harness_its_connection_cannot_serve(
    family: str, harness: str
) -> None:
    """Its agent was changed after the session was created."""
    note_session_labels("s1", routed_labels(f"{family}+isolated", CID))
    await prepare("s1", harness, fetch=_fetch_ok)
    # An enforcing project refuses a new session with such an ACP agent, so that is no way out.
    which = "another" if harness == "acp" else "this"
    says = f"the project's {family.title()} connection.* Start a new session with {which} agent"
    with pytest.raises(ProjectConnectionError, match=says):
        harness_env("s1", harness, {})


@pytest.mark.parametrize(
    ("enforced", "harness", "executor", "refused"),
    [
        ("claude", "claude-sdk", {}, "Start a new session in the project"),
        ("claude,codex", "codex", {}, "Start a new session in the project"),
        ("copilot", "acp:copilot-cli", {}, "Start a new session in the project"),
        # An ACP agent without a connection of its own could run any model.
        ("claude", "acp:other", {}, "Start a session with another agent"),
        ("claude", "codex", {}, None),
        ("claude", "claude-native", {}, None),
        ("", "claude-sdk", {}, None),
        ("unknown", "claude-sdk", {}, None),
        ("claude", "claude-sdk", {"auth": ApiKeyAuth(api_key="sk-agent")}, "own sign-in"),
        ("claude", "acp:other", {"auth": ApiKeyAuth(api_key="sk-agent")}, "another agent"),
        ("codex", "claude-sdk", {"auth": ApiKeyAuth(api_key="sk-agent")}, None),
    ],
)
@pytest.mark.usefixtures("host_config")
def test_a_session_without_the_connection_does_not_start_where_it_is_enforced(
    enforced: str, harness: str, executor: dict[str, Any], refused: str | None
) -> None:
    note_session_labels("s1", {ENFORCED_FAMILIES_LABEL_KEY: enforced})
    if refused:
        with pytest.raises(ProjectConnectionError, match=f"This project requires its.* {refused}"):
            _compose(harness, executor)
    else:
        assert _compose(harness, executor) == BUILT


TEAM_KEY = "sk-team-1234567890"
_TEAM_FAMILY = {"base_url": "https://team.example.com/v1", "api_key": TEAM_KEY}
TEAM_PROVIDER = {
    "kind": "gateway",
    "anthropic": {**_TEAM_FAMILY, "models": {"default": "team-claude"}},
    "openai": {**_TEAM_FAMILY, "models": {"default": "team-gpt"}},
}
FAMILY_OF = {"claude-sdk": "claude", "codex": "codex", "copilot": "copilot"}


@pytest.fixture
def host_config(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    for name in ("COPILOT_GITHUB_TOKEN", "GH_TOKEN", "GITHUB_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    return isolate_provider_resolution(monkeypatch, tmp_path / "config") / "config.yaml"


def _spawn(
    harness: str, executor: dict[str, Any] | None = None, *, model_override: str | None = None
) -> dict[str, str]:
    """The environment the runner starts session ``s1``'s *harness* with."""
    executor = executor or {}
    config = {"harness": harness, **executor.pop("config", {})}
    spec = AgentSpec(
        spec_version=1,
        name="agent",
        instructions="Help.",
        executor=ExecutorSpec(type="omnigent", config=config, **executor),
    )
    env = runner_app._build_spawn_env_from_spec(
        spec, harness, session_id="s1", model_override=model_override
    )
    assert env is not None
    return env


def _handed_over(env: dict[str, str]) -> bool:
    return HANDOFF_ENV in env or PROVIDER_ENV in env or KEY_ENV in env


@pytest.mark.parametrize("fetched", [True, False])
@pytest.mark.parametrize(
    ("harness", "executor", "applied"),
    [
        (
            "claude-sdk",
            {"auth": ProviderAuth("team")},
            ("HARNESS_CLAUDE_SDK_GATEWAY_BASE_URL", "https://team.example.com/v1"),
        ),
        (
            "codex",
            {"auth": ProviderAuth("team")},
            ("HARNESS_CODEX_GATEWAY_BASE_URL", "https://team.example.com/v1"),
        ),
        (
            "copilot",
            {"auth": ProviderAuth("team")},
            ("HARNESS_COPILOT_PROVIDER_BASE_URL", "https://team.example.com/v1"),
        ),
        (
            "claude-sdk",
            {"auth": ApiKeyAuth(api_key="sk-agent")},
            ("HARNESS_CLAUDE_SDK_API_KEY_HELPER", "printf %s sk-agent"),
        ),
        (
            "copilot",
            {"auth": ApiKeyAuth(api_key="gho_agent")},
            ("HARNESS_COPILOT_GITHUB_TOKEN", "gho_agent"),
        ),
    ],
)
def test_model_access_the_agent_names_outranks_an_optional_connection(
    harness: str,
    executor: dict[str, Any],
    applied: tuple[str, str],
    fetched: bool,
    host_config: Path,
) -> None:
    host_config.write_text(yaml.safe_dump({"providers": {"team": TEAM_PROVIDER}}))
    delivered = OPTIONAL if fetched else None
    route_session("s1", FAMILY_OF[harness], CID, delivered, refusal="declined", enforced=False)
    env = _spawn(harness, dict(executor))
    assert (applied[0], env.get(applied[0])) == applied
    assert not _handed_over(env)


@pytest.mark.parametrize("harness", ["claude-sdk", "copilot"])
def test_the_databricks_gateway_the_agent_names_outranks_an_optional_connection(
    harness: str, host_config: Path
) -> None:
    route_session("s1", FAMILY_OF[harness], CID, OPTIONAL)
    env = _spawn(harness, {"config": {"profile": "team"}, "model": "databricks-model"})
    gateway = {"claude-sdk": "HARNESS_CLAUDE_SDK_GATEWAY", "copilot": "HARNESS_COPILOT_GATEWAY"}
    assert env[gateway[harness]] == "true"
    assert not _handed_over(env)


@pytest.mark.usefixtures("host_config")
def test_a_codex_agent_locked_to_a_brokered_gateway_keeps_it() -> None:
    route_session("s1", "codex", CID, OPTIONAL)
    built = {"HARNESS_CODEX_BROKERED_GATEWAY": "true", "HARNESS_CODEX_GATEWAY": "true"}
    build = wrap_build_spawn_env(lambda spec, harness, **kwargs: built)
    locked = SimpleNamespace(executor=SimpleNamespace(config={"broker_gateway": True}))
    assert build(locked, "codex", session_id="s1") == built
    unlocked = SimpleNamespace(executor=SimpleNamespace(config={}))
    assert HANDOFF_ENV in build(unlocked, "codex", session_id="s1")


@pytest.mark.parametrize("harness", ["claude-sdk", "codex"])
def test_an_inference_binding_outranks_an_optional_connection(
    harness: str, host_config: Path
) -> None:
    bindings = {harness: {"provider": "team"}}
    host_config.write_text(
        yaml.safe_dump(
            {"providers": {"team": TEAM_PROVIDER}, "inference": {"harnesses": bindings}}
        )
    )
    route_session("s1", FAMILY_OF[harness], CID, OPTIONAL)
    env = _spawn(harness)
    prefix = "HARNESS_CLAUDE_SDK" if harness == "claude-sdk" else "HARNESS_CODEX"
    assert env[f"{prefix}_GATEWAY_BASE_URL"] == "https://team.example.com/v1"
    assert not _handed_over(env)
    # Agent authentication against the binding is refused before the connection is considered.
    with pytest.raises(OmnigentError, match="conflicts with that binding"):
        _spawn(harness, {"auth": ApiKeyAuth(api_key="sk-agent")})


@pytest.mark.parametrize("harness", ["claude-sdk", "codex", "copilot"])
def test_the_connection_outranks_the_default_provider_of_the_hosts_setup(
    harness: str, host_config: Path
) -> None:
    host_config.write_text(
        yaml.safe_dump(
            {
                "providers": {"team": {**TEAM_PROVIDER, "default": True}},
                "copilot": {"backend": "provider", "provider": "team"},
            }
        )
    )
    family = FAMILY_OF[harness]
    route_session("s1", family, CID, None, refusal="The key was declined")
    with pytest.raises(ProjectConnectionError, match="declined"):
        _spawn(harness)
    # Unrouted, the default provider carries the session.
    forget_sessions()
    assert "https://team.example.com/v1" in _spawn(harness).values()

    route_session("s1", family, CID, SDK_DELIVERED)
    env = _spawn(harness)
    assert _handed_over(env)
    if harness != "copilot":  # Copilot's harness clears these itself when it takes the route.
        assert not any(TEAM_KEY in value or "team.example.com" in value for value in env.values())


@pytest.mark.parametrize(
    ("harness", "default", "pick", "served"),
    [
        ("claude-sdk", "claude-sonnet-gw", "haiku", "claude-haiku"),
        ("codex", "gpt-5", "gpt-5-mini", "openai:gpt-5-mini"),
        # The Copilot harness gives a pick the connection's name itself.
        ("copilot", "gpt-5", "gpt-5-mini", "gpt-5-mini"),
    ],
)
def test_the_default_provider_of_the_hosts_setup_never_chooses_the_connections_model(
    harness: str, default: str, pick: str, served: str, host_config: Path
) -> None:
    # The setup also has its own model behind the name the agent picks.
    team = {
        name: {**family, "models": {**family["models"], pick: f"team-{pick}"}}
        for name, family in TEAM_PROVIDER.items()
        if name != "kind"
    }
    setup = {
        "providers": {"team": {"kind": "gateway", **team, "default": True}},
        "copilot": {"backend": "provider", "provider": "team"},
    }
    host_config.write_text(yaml.safe_dump(setup))
    model_env = f"HARNESS_{harness.upper().replace('-', '_')}_MODEL"
    assert _spawn(harness)[model_env].startswith("team-")

    family = FAMILY_OF[harness]
    route_session("s1", family, CID, SDK_DELIVERED)
    assert _spawn(harness)[model_env] == default
    # The agent's own model, and the session's pick over it.
    assert _spawn(harness, {"model": pick})[model_env] == served
    assert _spawn(harness, {"model": "other"}, model_override=pick)[model_env] == served
    # A connection that lists no model leaves the choice to the harness.
    route_session("s1", family, CID, replace(SDK_DELIVERED, models=()))
    assert not _spawn(harness).get(model_env)


@pytest.mark.parametrize("harness", ["claude-sdk", "codex", "copilot"])
@pytest.mark.usefixtures("host_config")
async def test_clearing_a_pick_starts_a_worker_without_the_runners_own_model(
    harness: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    model_env = f"HARNESS_{harness.upper().replace('-', '_')}_MODEL"
    monkeypatch.setenv(model_env, "inherited")
    monkeypatch.setitem(_HARNESS_MODULES, harness, "tests.runtime.harnesses._test_harness")
    route_session("s1", FAMILY_OF[harness], CID, replace(SDK_DELIVERED, models=()))
    seen = []
    with tempfile.TemporaryDirectory(
        prefix="conn-pm-", dir="/tmp" if sys.platform != "win32" else None
    ) as socket_root:
        manager = HarnessProcessManager(tmp_parent=Path(socket_root))
        await manager.start(sweep_orphans=False)
        try:
            for pick in ("picked", None, None):
                env = _spawn(harness, model_override=pick)
                client = await manager.get_client("s1", harness, env)
                value = (await client.get(f"/env/{model_env}")).json()["value"]
                seen.append((value, (await client.get("/pid")).json()["pid"]))
        finally:
            await manager.shutdown()
    assert [value for value, _pid in seen] == ["picked", "", ""]
    # The cleared pick starts a new worker, which the next turn keeps.
    assert seen[0][1] != seen[1][1] == seen[2][1]


@pytest.mark.parametrize("harness", ["claude-sdk", "copilot"])
@pytest.mark.usefixtures("host_config")
async def test_a_compaction_keeps_the_worker_that_runs_a_picked_model(
    harness: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(_HARNESS_MODULES, harness, "tests.runtime.harnesses._test_harness")
    route_session("s1", FAMILY_OF[harness], CID, SDK_DELIVERED)
    pids = []
    with tempfile.TemporaryDirectory(
        prefix="conn-pm-", dir="/tmp" if sys.platform != "win32" else None
    ) as socket_root:
        manager = HarnessProcessManager(tmp_parent=Path(socket_root))
        await manager.start(sweep_orphans=False)
        try:
            for pick, compacts in (("picked", False), (None, True), ("picked", False)):
                built = _spawn(harness, model_override=pick)
                env = worker_start_env("s1", harness, built, {}, keep_model=compacts)
                client = await manager.get_client("s1", harness, env)
                pids.append((await client.get("/pid")).json()["pid"])
        finally:
            await manager.shutdown()
    assert len(set(pids)) == 1


@pytest.mark.parametrize("harness", ["claude-sdk", "codex"])
async def test_a_worker_without_a_model_names_none(
    harness: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    isolate_claude_settings(monkeypatch, tmp_path)
    monkeypatch.setenv(f"HARNESS_{harness.upper().replace('-', '_')}_MODEL", "inherited")
    route_session("s1", FAMILY_OF[harness], CID, replace(_on_key("virtual_key"), models=()))
    assert await _worker_turn_model(monkeypatch, harness, None, None) is None


def test_an_agent_program_that_cannot_apply_the_agents_authentication_is_refused(
    host_config: Path,
) -> None:
    config = {
        "acp": {"agents": [{"name": "Copilot CLI", "command": "copilot --acp"}]},
        "providers": {"team": TEAM_PROVIDER},
    }
    binding = {"inference": {"harnesses": {"acp": {"provider": "team"}}}}
    # A binding limits this harness's models and configures no sign-in, so the connection holds.
    host_config.write_text(yaml.safe_dump({**config, **binding}))
    for delivered in (SDK_DELIVERED, OPTIONAL):
        route_session("s1", "copilot", CID, delivered)
        assert _handed_over(_spawn("acp:copilot-cli"))
    host_config.write_text(yaml.safe_dump(config))
    with pytest.raises(
        ProjectConnectionError,
        match=r"executor\.auth can't be used together with the project's connection\.",
    ) as refused:
        _spawn("acp:copilot-cli", {"auth": ApiKeyAuth(api_key="sk-agent")})
    assert "sk-agent" not in refused.value.message and KEY not in refused.value.message


BUILT = {"BUILT": "by upstream"}
AUTH = {"auth": ApiKeyAuth(api_key="sk-agent")}
PROFILE = {"config": {"profile": "team"}}
BROKERED = {"config": {"broker_gateway": True}}
NAMED = [
    *((harness, AUTH, "executor.auth") for harness in (*FAMILY_OF, "acp:copilot-cli")),
    *((harness, PROFILE, "Databricks profile") for harness in (*FAMILY_OF, "acp:copilot-cli")),
    ("codex", BROKERED, "brokered gateway"),
    ("claude-sdk", {}, "inference binding for claude-sdk"),
    ("codex", {}, "inference binding for codex"),
]
REPLY = {
    "connected": True,
    "api_key": KEY,
    "base_url": "https://gateway.example.com/v1",
    "models": [{"id": "gateway-model", "default": True}],
}
KEY_MISSING = {"connected": False, "problem": "connection_key_missing", "family": "claude"}
NOT_ALLOWED = {
    "connected": False,
    "problem": "gateway_not_allowed",
    "gateway": "https://other.example.com",
    "shared": True,
}


async def _route_from_reply(harness: str, reply: dict[str, Any] | None) -> None:
    """Prepare ``s1`` from the server's *reply*; ``None`` is a server that cannot be reached."""

    def answer(request: httpx.Request) -> httpx.Response:
        if reply is None:
            raise httpx.ConnectError("refused", request=request)
        return httpx.Response(200, json=reply)

    async def signed_in(server_url: str) -> dict[str, str]:
        return {}

    async def fetch(connection_id: str, **kwargs: Any) -> DeliveredConnection:
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            return await fetch_managed_connection(
                connection_id,
                client=client,
                environ={RUNNER_TUNNEL_BINDING_TOKEN_ENV_VAR: "fixture-token"},
                auth_headers=signed_in,
                **kwargs,
            )

    note_session_labels("s1", routed_labels(FAMILY_OF.get(harness, "copilot"), CID))
    await prepare("s1", harness.split(":")[0], fetch=fetch)


def _compose(harness: str, named: dict[str, Any]) -> dict[str, str]:
    """The spawn environment over a builder that applied the agent's choice."""
    build = wrap_build_spawn_env(lambda spec, harness, **kwargs: dict(BUILT))
    executor = SimpleNamespace(**{"config": {}, "auth": None, **named})
    return build(SimpleNamespace(executor=executor), harness, session_id="s1")


def _bind_sdk_harnesses(host_config: Path) -> None:
    bindings = {harness: {"provider": "team"} for harness in ("claude-sdk", "codex")}
    config = {"providers": {"team": TEAM_PROVIDER}, "inference": {"harnesses": bindings}}
    host_config.write_text(yaml.safe_dump(config))


@pytest.mark.parametrize("said", [{"enforced": True}, {}], ids=["enforced", "older-server"])
@pytest.mark.parametrize(("harness", "named", "message"), NAMED)
async def test_an_enforced_connection_refuses_other_model_access(
    harness: str, named: dict[str, Any], message: str, said: dict[str, bool], host_config: Path
) -> None:
    if not named:
        _bind_sdk_harnesses(host_config)
    await _route_from_reply(harness, {**REPLY, **said})
    with pytest.raises(ProjectConnectionError) as refused:
        _compose(harness, named)
    text = refused.value.message
    assert message in text and "which the project requires" in text
    assert 'turn off "Require this connection"' in text
    assert "sk-agent" not in text and KEY not in text


@pytest.mark.parametrize(
    "reply",
    [REPLY, KEY_MISSING, NOT_ALLOWED],
    ids=["delivered", "key-missing", "gateway-not-allowed"],
)
@pytest.mark.parametrize(("harness", "named", "message"), NAMED)
async def test_other_model_access_replaces_an_optional_connection(
    harness: str,
    named: dict[str, Any],
    message: str,
    reply: dict[str, Any],
    host_config: Path,
) -> None:
    if not named:
        _bind_sdk_harnesses(host_config)
    await _route_from_reply(harness, {**reply, "enforced": False})
    if harness.startswith("acp:"):
        with pytest.raises(
            ProjectConnectionError, match="can't be used together with the project's connection\\."
        ):
            _compose(harness, named)
    else:
        assert _compose(harness, named) == BUILT


@pytest.mark.parametrize(
    ("reply", "reason"),
    [
        (None, "can't reach the server"),
        ({"connected": False}, "no longer use it"),
        (KEY_MISSING, "no inference API key"),
        (NOT_ALLOWED, "An administrator can add it, or change the address"),
    ],
)
@pytest.mark.usefixtures("host_config")
async def test_a_connection_whose_enforcement_is_unknown_is_not_replaced(
    reply: dict[str, Any] | None, reason: str
) -> None:
    await _route_from_reply("claude-sdk", reply)
    for named in ({}, AUTH, PROFILE):
        with pytest.raises(ProjectConnectionError, match=reason):
            _compose("claude-sdk", named)


def _enforcing(family: str, enforce: bool = True) -> dict[str, Any]:
    """A project of the session's owner that binds a connection for *family*."""
    binding = {"source": "managed", "connection_id": CID, "enforce": enforce}
    return {"config": {"connections": {family: binding}}}


async def _until(condition: Callable[[], object]) -> None:
    async with asyncio.timeout(budget(10)):
        while not condition():
            await asyncio.sleep(0.01)


@pytest.mark.parametrize(
    ("harness", "family", "held", "refusal"),
    [
        ("claude-sdk", "claude", "fetch", None),
        ("codex", "codex", "fetch", None),
        ("copilot", "copilot", "fetch", None),
        ("acp:copilot-cli", "copilot", "fetch", None),
        # The init has not asked for the route yet: the message asks, and the init joins.
        ("claude-sdk", "claude", "spec", None),
        ("claude-sdk", "claude", "fetch", "The key was declined."),
        ("claude-sdk", None, "spec", None),
    ],
    ids=["claude-sdk", "codex", "copilot", "copilot-cli", "before-the-route", "refused", "none"],
)
async def test_a_message_during_session_init_starts_on_the_sessions_connection(
    harness: str,
    family: str | None,
    held: str,
    refusal: str | None,
    host_config: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    agents = [{"name": "Copilot CLI", "command": "copilot --acp"}]
    host_config.write_text(yaml.safe_dump({"acp": {"agents": agents}}))
    release = asyncio.Event()
    fetched: list[str] = []
    spec_reads: list[str] = []

    async def fetch(connection_id: str, **kwargs: Any) -> DeliveredConnection:
        fetched.append(connection_id)
        if held == "fetch":
            await release.wait()
        if refusal:
            raise ProjectConnectionError(refusal)
        return DELIVERED if family == "copilot" else SDK_DELIVERED

    async def resolve(agent_id: str, session_id: str | None = None) -> AgentSpec:
        spec_reads.append(agent_id)
        if held == "spec" and len(spec_reads) == 1:  # only the init's read waits
            await release.wait()
        executor = ExecutorSpec(type="omnigent", config={"harness": harness})
        return AgentSpec(spec_version=1, name="agent", instructions="Help.", executor=executor)

    monkeypatch.setenv("RUNNER_SERVER_URL", "http://server.example.com")
    monkeypatch.setattr(
        harness_connection,
        "prepare_route",
        partial(harness_connection.prepare_route, fetch=fetch),
    )
    harness_client = _ScriptedHarnessClient([])
    manager = _FakeProcessManager(harness_client)
    app = runner_app.create_runner_app(
        process_manager=manager,  # type: ignore[arg-type]
        spec_resolver=resolve,
        server_client=NullServerClient(),  # type: ignore[arg-type]
        resource_registry=SessionResourceRegistry(terminal_registry=None),
    )
    session_id, agent_id = uuid.uuid4().hex, uuid.uuid4().hex
    envelope = {
        "protocol_version": 2,
        "server_version": "0",
        "session_id": session_id,
        "agent_id": agent_id,
        "snapshot": {
            "created_at": 1,
            "updated_at": 1,
            "labels": routed_labels(family, CID) if family else {},
        },
        "suppress_recovery_turn": True,
    }
    message = {
        "type": "message",
        "role": "user",
        "agent_id": agent_id,
        "content": [{"type": "input_text", "text": "hello"}],
    }
    async with _runner_client(app) as client:
        body = {"session_id": session_id, "agent_id": agent_id, "session_init": envelope}
        init = asyncio.create_task(client.post("/v1/sessions", json=body))
        await _until(lambda: fetched if held == "fetch" else spec_reads)
        accepted = await client.post(f"/v1/sessions/{session_id}/events", json=message)
        assert accepted.status_code == 202, accepted.text
        if family:
            await asyncio.sleep(0.2)  # the turn gets as far as it can before the init goes on
        else:
            await _until(lambda: harness_client.posted_bodies)  # no connection, no wait
        release.set()
        await asyncio.gather(init, return_exceptions=True)
        if refusal:
            await _until(lambda: f"turn setup failed for {session_id}: {refusal}" in caplog.text)
            assert not harness_client.posted_bodies
        else:
            await _until(lambda: harness_client.posted_bodies)
            assert "turn setup failed" not in caplog.text
            assert all(_handed_over(env) == bool(family) for *_, env in manager.get_client_calls)

    assert fetched == ([CID] if family else [])


@pytest.mark.parametrize(
    ("harness", "family", "session_status", "feature_on", "outcome", "project", "stamped"),
    [
        ("claude-sdk", "claude", 200, True, "routed", None, None),
        ("codex", "codex", 200, True, "routed", None, None),
        ("copilot", "copilot", 200, True, "routed", None, None),
        ("acp:copilot-cli", "copilot", 200, True, "routed", None, None),
        ("claude-sdk", "claude", 200, False, "own login", None, None),
        ("claude-sdk", None, 200, True, "own login", None, None),
        ("claude-sdk", "claude", 404, True, "refused", None, None),
        # A server without connections: an unreadable session runs as upstream's does.
        ("claude-sdk", None, 404, False, "own login", None, None),
        # No connection serves this harness, so its labels are never asked for.
        # Omnigent refuses Pi on Windows.
        ("pi", None, 404, True, "refused" if sys.platform == "win32" else "own login", None, None),
        # Without a connection, its project decides.
        ("claude-sdk", None, 200, True, "refused", _enforcing("claude"), None),
        ("codex", None, 200, True, "refused", _enforcing("codex"), None),
        ("copilot", None, 200, True, "refused", _enforcing("copilot"), None),
        ("acp:copilot-cli", None, 200, True, "refused", _enforcing("copilot"), None),
        ("claude-sdk", None, 200, True, "own login", _enforcing("codex"), None),
        ("claude-sdk", None, 200, True, "own login", _enforcing("claude", False), None),
        ("claude-sdk", None, 200, False, "own login", _enforcing("claude"), None),
        # The init names nothing for a project of somebody else, so neither does this.
        ("claude-sdk", None, 200, True, "own login", {"config": {}, "shared": True}, None),
        ("claude-sdk", None, 200, True, "own login", 404, None),
        ("claude-sdk", None, 200, True, "refused", 500, None),
        # The server could not read the project for the init.
        ("claude-sdk", None, 200, True, "refused", _enforcing("claude"), "unknown"),
        ("claude-sdk", None, 200, True, "own login", _enforcing("codex"), "unknown"),
        ("claude-sdk", None, 200, True, "refused", 500, "unknown"),
        # No answer now: what the init named stays.
        ("claude-sdk", None, 200, True, "own login", 500, ""),
        ("claude-sdk", None, 404, True, "own login", None, ""),
        ("claude-sdk", None, 200, True, "refused", 500, "claude"),
        # Not found can mean that this user may not see it.
        ("claude-sdk", None, 200, True, "own login", 404, ""),
        ("claude-sdk", None, 200, True, "own login", 404, "unknown"),
        ("claude-sdk", None, 200, True, "refused", 404, "claude"),
    ],
)
async def test_a_message_without_a_session_init_never_leaves_the_sessions_connection(
    harness: str,
    family: str | None,
    session_status: int,
    feature_on: bool,
    outcome: str,
    project: dict[str, Any] | int | None,
    stamped: str | None,
    host_config: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    agents = [{"name": "Copilot CLI", "command": "copilot --acp"}]
    host_config.write_text(yaml.safe_dump({"acp": {"agents": agents}}))
    session_id, agent_id = uuid.uuid4().hex, uuid.uuid4().hex

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/info":
            return httpx.Response(200, json={"features": {"project_connections": feature_on}})
        if request.url.path == f"/v1/sessions/{session_id}":
            labels = routed_labels(family, CID) if family else {}
            body = {"id": session_id, "agent_id": agent_id, "created_at": 1, "labels": labels}
            body["project_id"] = None if project is None else "p1"
            return httpx.Response(session_status, json=body if session_status == 200 else {})
        if request.url.path == "/v1/projects/p1":
            if isinstance(project, int):
                return httpx.Response(project)
            return httpx.Response(200, json=project)
        return httpx.Response(200, json={})

    async def fetch(connection_id: str, **kwargs: Any) -> DeliveredConnection:
        return DELIVERED if family == "copilot" else SDK_DELIVERED

    async def resolve(agent_id: str, session_id: str | None = None) -> AgentSpec:
        executor = ExecutorSpec(type="omnigent", config={"harness": harness})
        return AgentSpec(spec_version=1, name="agent", instructions="Help.", executor=executor)

    monkeypatch.setenv("RUNNER_SERVER_URL", "http://server.example.com")
    monkeypatch.setattr(
        harness_connection,
        "prepare_route",
        partial(harness_connection.prepare_route, fetch=fetch),
    )
    if stamped is not None:
        note_session_labels(session_id, {ENFORCED_FAMILIES_LABEL_KEY: stamped})
    harness_client = _ScriptedHarnessClient([])
    manager = _FakeProcessManager(harness_client)
    message = {
        "type": "message",
        "role": "user",
        "agent_id": agent_id,
        "content": [{"type": "input_text", "text": "hello"}],
    }
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(answer), base_url="http://server.example.com"
    ) as server_client:
        app = runner_app.create_runner_app(
            process_manager=manager,  # type: ignore[arg-type]
            spec_resolver=resolve,
            server_client=server_client,
            resource_registry=SessionResourceRegistry(terminal_registry=None),
        )
        async with _runner_client(app) as client:
            await client.post(f"/v1/sessions/{session_id}/events", json=message)
            if outcome == "refused":
                await _until(lambda: f"turn setup failed for {session_id}" in caplog.text)
            else:
                await _until(lambda: harness_client.posted_bodies)

    handed_over = [_handed_over(env) for *_, env in manager.get_client_calls]
    assert handed_over == ([] if outcome == "refused" else [outcome == "routed"])


_NONE: dict[str, Any] = {"config": {}}
_RUNS, _REFUSED = "runs", "requires its Claude connection"
_UNKNOWN = "could not check the project's connections"


@pytest.mark.parametrize(
    ("init", "turns", "asked"),
    [
        # What the message says, what the server would answer, and how the turn ends.
        pytest.param("", [("", 500, _RUNS), ("claude", 500, _REFUSED)], 0, id="switched-on"),
        pytest.param("claude", [("claude", 500, _REFUSED), ("", 500, _RUNS)], 0, id="off"),
        pytest.param(
            None,
            [("claude", _enforcing("claude"), _REFUSED), ("", 500, _RUNS), ("codex", 500, _RUNS)],
            1,
            id="off-after-a-restart",
        ),
        pytest.param(
            None,
            [("", _NONE, _RUNS), ("claude", 500, _REFUSED)],
            1,
            id="switched-on-after-a-restart",
        ),
        pytest.param(None, [("", 500, _RUNS)], 1, id="the-message-knows-what-the-read-cannot"),
        # The runner started these turns itself.
        pytest.param(
            "claude",
            [(None, _enforcing("claude"), _REFUSED), (None, _NONE, _RUNS)],
            2,
            id="own-off",
        ),
        pytest.param(
            "", [(None, _NONE, _RUNS), (None, _enforcing("claude"), _REFUSED)], 2, id="own-on"
        ),
        # Nobody can read the project for a moment.
        pytest.param("", [("unknown", 500, _RUNS), ("", 500, _RUNS)], 1, id="allowed-goes-on"),
        pytest.param("claude", [("unknown", 500, _REFUSED)], 1, id="refused-stays-refused"),
        pytest.param("unknown", [("unknown", 500, _UNKNOWN), ("", 500, _RUNS)], 1, id="no-idea"),
        # A project that is not found: gone, or hidden from this user.
        pytest.param(
            "claude",
            [(None, 404, _REFUSED), (None, 404, _REFUSED), ("", 404, _RUNS)],
            2,
            id="hidden-stays-refused",
        ),
        pytest.param(
            "", [(None, 404, _RUNS), (None, _enforcing("claude"), _REFUSED)], 2, id="found-again"
        ),
        pytest.param("claude", [(None, 404, _REFUSED), (None, "gone", _RUNS)], 1, id="deleted"),
        # A session in no project.
        pytest.param("absent", [("", 500, _RUNS), (None, 500, _RUNS)], 0, id="no-project"),
    ],
)
@pytest.mark.usefixtures("host_config")
async def test_a_change_of_the_projects_rule_counts_at_the_next_turn(
    init: str | None,
    turns: list[tuple[str | None, dict[str, Any] | int | str, str]],
    asked: int,
) -> None:
    project: dict[str, Any] | int | str = 500
    projects_read = 0
    requests: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        nonlocal projects_read
        requests.append(request.url.path)
        if request.url.path == "/v1/info":
            return httpx.Response(200, json={"features": {"project_connections": True}})
        if request.url.path == "/v1/projects/p1":
            projects_read += 1
            if isinstance(project, int):
                return httpx.Response(project)
            return httpx.Response(200, json=project)
        filed_in = None if project == "gone" else "p1"  # deleting a project unfiles its sessions
        return httpx.Response(200, json={"id": "s1", "project_id": filed_in, "labels": {}})

    if init is not None:
        labels = {} if init == "absent" else {ENFORCED_FAMILIES_LABEL_KEY: init}
        note_session_labels("s1", labels)
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(answer), base_url="http://server.example.com"
    ) as server_client:
        for told, project, ends in turns:
            message = {} if told is None else {ENFORCED_FAMILIES_LABEL_KEY: told}

            async def turn(message: dict[str, str] = message) -> None:
                await launch_contributions.session_route_ready(
                    "s1", "claude-sdk", server_client, message
                )
                assert _compose("claude-sdk", {}) == BUILT

            if ends == _RUNS:
                await turn()
            else:
                with pytest.raises(ProjectConnectionError, match=ends):
                    await turn()
    assert projects_read == asked
    assert bool(requests) is bool(asked)


@pytest.mark.parametrize(("known", "ends"), [("", _RUNS), ("claude", _REFUSED)])
@pytest.mark.usefixtures("host_config")
async def test_a_turn_with_a_known_rule_does_not_wait_for_a_slow_server(
    known: str, ends: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(project_connection_runner, "_NEW_RULE_TIMEOUT_S", 0.05)

    async def hang(_request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(30)
        raise AssertionError("the turn waited for the server")

    note_session_labels("s1", {ENFORCED_FAMILIES_LABEL_KEY: known})
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(hang), base_url="http://server.example.com"
    ) as server_client:
        ready = launch_contributions.session_route_ready("s1", "claude-sdk", server_client, {})
        await asyncio.wait_for(ready, 5)
    if ends == _RUNS:
        assert _compose("claude-sdk", {}) == BUILT
    else:
        with pytest.raises(ProjectConnectionError, match=ends):
            _compose("claude-sdk", {})


@pytest.mark.parametrize("known", ["claude", "unknown"])
@pytest.mark.usefixtures("host_config")
async def test_a_server_that_switched_connections_off_requires_nothing_any_more(
    known: str,
) -> None:
    """Such a server says nothing about the project in its messages."""
    asked: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.path)
        return httpx.Response(200, json={"features": {"project_connections": False}})

    note_session_labels("s1", {ENFORCED_FAMILIES_LABEL_KEY: known})
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(answer), base_url="http://server.example.com"
    ) as server_client:
        for _turn in range(2):
            await launch_contributions.session_route_ready("s1", "claude-sdk", server_client, {})
            assert _compose("claude-sdk", {}) == BUILT
    assert asked == ["/v1/info"]


def test_an_init_that_could_not_read_the_project_keeps_the_known_rule() -> None:
    for known in ("", "claude"):
        note_session_labels("s1", {ENFORCED_FAMILIES_LABEL_KEY: known})
        note_session_labels("s1", {ENFORCED_FAMILIES_LABEL_KEY: "unknown", "team": "a"})
        labels = launch_contributions._sessions["s1"].labels
        assert labels == {ENFORCED_FAMILIES_LABEL_KEY: known, "team": "a"}
