"""A managed connection as the Copilot SDK provider and the Copilot CLI environment."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from omnigent._fork import copilot_routes
from omnigent._fork.copilot_routes import (
    cli_provider_env,
    route_model,
    sdk_provider_config,
)
from omnigent.inner import copilot_provider
from omnigent.inner.copilot_executor import CopilotExecutor, CopilotGatewayConfig
from omnigent.inner.copilot_provider import (
    KEY_ENV,
    PROVIDER_ENV,
    CopilotProviderError,
    copilot_route,
    provider_from_env,
    provider_handoff_env,
    route_family,
    take_provider,
)
from omnigent.inner.executor import ExecutorConfig
from omnigent.runtime.launch_contributions import LaunchRequest, LaunchStage, apply_contribution
from tests.inner.test_copilot_executor import _install_fake_copilot, _user

KEY = "sk-fixture-1234567890"
BASE_URL = "https://gateway.example.com/v1"
MODELS = (
    {"id": "small", "wire_api": "chat", "vision": False},
    {
        "id": "large",
        "default": True,
        "wire_api": "responses",
        "context_window": 200000,
        "vision": True,
    },
    {"id": "unknown"},
)


def _handoff() -> dict[str, str]:
    return provider_handoff_env(copilot_route(BASE_URL, KEY, MODELS))


def test_the_handoff_round_trips_and_keeps_the_key_out_of_repr() -> None:
    route = provider_from_env(_handoff())
    assert route is not None
    family = route_family(route)
    assert (family.base_url, family.api_key) == (BASE_URL, KEY)
    assert list(route.models) == ["small", "large", "unknown"]
    assert [info.default for info in route.models.values()] == [False, True, False]
    assert [info.vision for info in route.models.values()] == [False, True, False]
    assert route.models["small"].wire_api == "chat"
    assert route.models["large"].wire_api == "responses"
    assert route.models["large"].max_prompt_tokens == 200000
    assert route.models["small"].max_prompt_tokens is None
    assert route.headers == ()
    assert KEY not in repr(route)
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


def test_only_an_absent_model_and_auto_use_the_connection_default() -> None:
    route = copilot_route(BASE_URL, KEY, MODELS)
    assert route_model(route, "small") == "small"
    assert route_model(route, "claude-haiku-4.5") == "claude-haiku-4.5"
    assert route_model(route, None) == "large"
    assert route_model(copilot_route(BASE_URL, KEY, ({"id": "only"},)), None) == "only"
    assert route_model(copilot_route(BASE_URL, KEY, ()), "any") == "any"
    assert route_model(copilot_route(BASE_URL, KEY, ()), None) is None
    assert route_model(route, "auto") == route_model(route, "Auto") == "large"
    # A gateway that has a model of that name serves it.
    listed = copilot_route(BASE_URL, KEY, ({"id": "small", "default": True}, {"id": "auto"}))
    assert route_model(listed, "auto") == "auto"
    assert cli_provider_env(listed, "auto")["COPILOT_MODEL"] == "auto"


@pytest.mark.parametrize("auto", ["auto", "Auto"])
def test_auto_is_refused_on_a_connection_without_models(auto: str) -> None:
    route = copilot_route(BASE_URL, KEY, ())
    for start_with in (sdk_provider_config, cli_provider_env):
        with pytest.raises(CopilotProviderError, match="offers no models"):
            start_with(route, route_model(route, auto))


def test_the_sdk_provider_config_follows_the_model() -> None:
    provider = copilot_route(BASE_URL, KEY, MODELS)
    assert sdk_provider_config(provider, "large") == {
        "type": "openai",
        "base_url": BASE_URL,
        "api_key": KEY,
        "wire_api": "responses",
        "max_prompt_tokens": 200000,
        "vision": True,
    }
    assert sdk_provider_config(provider, "small")["wire_api"] == "completions"
    assert "max_prompt_tokens" not in sdk_provider_config(provider, "small")


def test_the_cli_environment_names_the_gateway_and_model() -> None:
    env = cli_provider_env(copilot_route(BASE_URL, KEY, MODELS), "large")
    assert env == {
        "COPILOT_PROVIDER_TYPE": "openai",
        "COPILOT_PROVIDER_BASE_URL": BASE_URL,
        "COPILOT_PROVIDER_API_KEY": KEY,
        "COPILOT_PROVIDER_WIRE_API": "responses",
        "COPILOT_MODEL": "large",
        "COPILOT_TELEMETRY_DISABLED": "true",
        "COPILOT_PROVIDER_MAX_PROMPT_TOKENS": "200000",
        "COPILOT_PROVIDER_VISION": "true",
    }


def test_taking_the_provider_removes_the_whole_handoff_from_the_environment() -> None:
    # The headers can carry a passthrough key; the SDK hands its environment to its tools.
    environ = _handoff()
    assert take_provider(environ) is not None
    assert KEY_ENV not in environ and PROVIDER_ENV not in environ


@pytest.fixture
def routed_sdk_creates(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    state = _install_fake_copilot(monkeypatch, [[]])
    monkeypatch.setattr(
        sys.modules["copilot"],
        "ModelCapabilitiesOverride",
        SimpleNamespace(from_dict=lambda value: value),
        raising=False,
    )
    for name, value in _handoff().items():
        monkeypatch.setenv(name, value)
    return state["create_kwargs"]


@pytest.mark.parametrize(
    ("requested", "selected", "wire", "vision"),
    [
        (None, "large", "responses", True),
        ("auto", "large", "responses", True),
        ("openai:small", "small", "completions", False),
        ("unknown", "unknown", "completions", False),
        ("azure:claude-fable-5-2", "azure:claude-fable-5-2", "responses", False),
        (
            "github-copilot:claude-fable-5.2",
            "github-copilot:claude-fable-5.2",
            "completions",
            False,
        ),
        ("databricks-custom", "databricks-custom", "completions", False),
    ],
)
async def test_a_routed_copilot_sdk_session_runs_on_the_provider(
    routed_sdk_creates: list[dict[str, Any]],
    requested: str | None,
    selected: str,
    wire: str,
    vision: bool,
) -> None:
    build = copilot_provider.wrap_build_copilot_executor(
        lambda: CopilotExecutor(github_token="fixture-token")
    )
    executor = build()
    assert KEY_ENV not in os.environ
    config = ExecutorConfig(model=requested)
    _ = [event async for event in executor.run_turn([_user("hi", "conv1")], [], "", config)]
    (kwargs,) = routed_sdk_creates
    assert kwargs["model"] == f"omnigent/{selected}"
    # The session's own come first; this connection's models span both APIs.
    named, model = kwargs["inference"]["providers"][0], kwargs["inference"]["models"][0]
    assert model["wire_model"] == selected
    assert named["wire_api"] == wire
    if vision:
        assert model["capabilities"] == {"supports": {"vision": True}}
    else:
        assert "capabilities" not in model  # text-only keeps the SDK default
    assert "vision" not in named
    assert named["base_url"] == BASE_URL
    assert named["api_key"] == KEY
    assert kwargs["inference"]["default_provider"] == named["name"]
    assert kwargs["github"] == {"capi": {"enabled": False}}


async def _routed_session(creates: list[dict[str, Any]], model: str) -> dict[str, Any]:
    build = copilot_provider.wrap_build_copilot_executor(
        lambda: CopilotExecutor(github_token="fixture-token")
    )
    config = ExecutorConfig(model=model)
    _ = [event async for event in build().run_turn([_user("hi", "conv1")], [], "", config)]
    (kwargs,) = creates
    return kwargs


async def test_a_routed_session_names_the_other_apis_provider_for_sub_agents(
    routed_sdk_creates: list[dict[str, Any]],
) -> None:
    inference = (await _routed_session(routed_sdk_creates, "large"))["inference"]

    wires = {named["name"]: named["wire_api"] for named in inference["providers"]}
    assert wires == {"omnigent": "responses", "omnigent-completions": "completions"}
    assert [f"{entry['provider']}/{entry['id']}" for entry in inference["models"]] == [
        "omnigent/large",
        "omnigent-completions/small",
        "omnigent-completions/unknown",
    ]


@pytest.mark.parametrize(
    ("named", "called"),
    [
        ("small", "omnigent-completions/small"),
        ("openai:small", "omnigent-completions/small"),
        ("large", "omnigent/large"),
        ("auto", "omnigent/large"),
        ("omnigent-completions/small", None),
        ("another-model", None),
        (None, None),
    ],
)
async def test_a_bare_sub_agent_model_is_called_over_its_own_api(
    routed_sdk_creates: list[dict[str, Any]], named: str | None, called: str | None
) -> None:
    kwargs = await _routed_session(routed_sdk_creates, "large")
    hook = kwargs["hooks"]["handlers"]["on_pre_tool_use"]
    arguments = {"prompt": "x"} if named is None else {"prompt": "x", "model": named}

    output = await hook({"toolName": "task", "toolArgs": arguments}, {})

    assert (output or {}).get("modifiedArgs") == (
        None if called is None else {"prompt": "x", "model": called}
    )


@pytest.mark.parametrize(
    ("named", "called"),
    [("auto", "large"), ("Auto", "large"), ("small", None), ("large", None), (None, None)],
)
async def test_a_sub_agent_on_auto_runs_the_default_when_all_models_share_an_api(
    routed_sdk_creates: list[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
    named: str | None,
    called: str | None,
) -> None:
    models = ({"id": "small", "wire_api": "chat"}, {**MODELS[1], "wire_api": "chat"})
    for name, value in provider_handoff_env(copilot_route(BASE_URL, KEY, models)).items():
        monkeypatch.setenv(name, value)
    kwargs = await _routed_session(routed_sdk_creates, "small")
    hook = kwargs["hooks"]["handlers"]["on_pre_tool_use"]
    arguments = {"prompt": "x"} if named is None else {"prompt": "x", "model": named}

    output = await hook({"toolName": "task", "toolArgs": arguments}, {})

    assert (output or {}).get("modifiedArgs") == (
        None if called is None else {"prompt": "x", "model": called}
    )


async def test_a_copilot_sdk_session_keeps_its_provider_after_a_failed_turn(
    routed_sdk_creates: list[dict[str, Any]],
) -> None:
    build = copilot_provider.wrap_build_copilot_executor(
        lambda: CopilotExecutor(github_token="fixture-token")
    )
    build()
    # The worker builds a new executor after an error; the handoff left the environment.
    _ = [e async for e in build().run_turn([_user("hi", "conv1")], [], "", ExecutorConfig())]
    (kwargs,) = routed_sdk_creates
    for named in kwargs["inference"]["providers"]:
        assert (named["base_url"], named["api_key"]) == (BASE_URL, KEY)
    assert kwargs["inference"]["providers"]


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


def test_a_managed_connection_clears_the_gateway_and_provider_settings_before_the_build(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name, value in _handoff().items():
        monkeypatch.setenv(name, value)
    transport = {
        "HARNESS_COPILOT_GATEWAY": "true",
        "HARNESS_COPILOT_PROVIDER_BASE_URL": "https://llm.example.com/v1",
        "HARNESS_COPILOT_PROVIDER_TYPE": "openai",
        "HARNESS_COPILOT_PROVIDER_AUTH_COMMAND": "printf fixture-key",
        "HARNESS_COPILOT_PROVIDER_WIRE_API": "responses",
    }
    for name, value in transport.items():
        monkeypatch.setenv(name, value)
    seen: list[dict[str, str | None]] = []

    def build() -> SimpleNamespace:
        seen.append({name: os.environ.get(name) for name in transport})
        return SimpleNamespace(_model_override=None)

    copilot_provider.wrap_build_copilot_executor(build)()
    assert seen == [dict.fromkeys(transport, "")]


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
    monkeypatch: pytest.MonkeyPatch, routed_sdk_creates: list[dict[str, Any]]
) -> None:
    minted: list[str] = []

    async def _mint(command: str) -> str:
        minted.append(command)
        return "gateway-token"

    monkeypatch.setattr("omnigent.inner.copilot_executor._mint_gateway_token", _mint)
    gateway = CopilotGatewayConfig(host="https://workspace.example.com", auth_command="mint")
    executor = copilot_provider.wrap_build_copilot_executor(
        lambda: CopilotExecutor(model="claude-haiku-4.5", gateway=gateway)
    )()
    _ = [event async for event in executor.run_turn([_user("hi", "conv1")], [], "")]
    (kwargs,) = routed_sdk_creates
    assert minted == []
    named = kwargs["inference"]["providers"][0]
    assert named["base_url"] == BASE_URL
    assert kwargs["model"] == "omnigent/claude-haiku-4.5"


def _acp_env(executor: Any, inherited: dict[str, str]) -> dict[str, str]:
    """The agent's spawn environment after the connection's launch contribution."""
    env = dict(inherited)
    request = LaunchRequest(
        LaunchStage.AGENT_PROCESS, "acp", "acp", None, inherited, executor=executor
    )
    if contribution := copilot_routes.acp_spawn_contribution(request):
        apply_contribution(env, contribution)
    return env


def _acp(command: str, inherited: dict[str, str]) -> dict[str, str]:
    config = SimpleNamespace(command=command)
    return _acp_env(SimpleNamespace(_config=config, _argv=command.split()), inherited)


@pytest.mark.parametrize(
    ("command", "ref", "host_env", "inherited", "added"),
    [
        # The row's case: the configured reference reaches the runner, not the agent.
        (
            "copilot --acp",
            "env:WORK_TOKEN",
            {"WORK_TOKEN": "t1"},
            {},
            {"COPILOT_GITHUB_TOKEN": "t1"},
        ),
        ("copilot --acp", None, {"GH_TOKEN": "t2"}, {}, {"GH_TOKEN": "t2"}),
        ("copilot --acp", "env:UNSET_TOKEN", {}, {}, {}),
        # Where the setup puts a token; one that is gone leaves the sign-in to the CLI.
        ("copilot --acp", "keychain:copilot", {}, {}, {"COPILOT_GITHUB_TOKEN": "stored"}),
        ("copilot --acp", "keychain:gone", {"GH_TOKEN": "t2"}, {}, {"GH_TOKEN": "t2"}),
        ("copilot --acp", "keychain:copilot", {}, {"GH_TOKEN": "own"}, {}),
        ("other-agent acp", "keychain:copilot", {}, {}, {}),
        ("./copilot --acp", "keychain:copilot", {}, {}, {}),
        # A token the agent's own env_passthrough names is kept as it is.
        (
            "copilot --acp",
            "env:WORK_TOKEN",
            {"WORK_TOKEN": "t1"},
            {"GH_TOKEN": "own"},
            {},
        ),
        ("other-agent acp", "env:WORK_TOKEN", {"WORK_TOKEN": "t1", "GH_TOKEN": "t2"}, {}, {}),
        ("./copilot --acp", None, {"GH_TOKEN": "t2"}, {}, {}),
    ],
)
def test_an_acp_agent_on_its_own_account_gets_the_token_only_when_it_is_copilot(
    monkeypatch: pytest.MonkeyPatch,
    command: str,
    ref: str | None,
    host_env: dict[str, str],
    inherited: dict[str, str],
    added: dict[str, str],
) -> None:
    monkeypatch.delenv(PROVIDER_ENV, raising=False)
    for name in ("COPILOT_GITHUB_TOKEN", "GH_TOKEN", "GITHUB_TOKEN", "UNSET_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    for name, value in host_env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(
        "omnigent.onboarding.copilot_auth.copilot_github_token_ref", lambda config=None: ref
    )
    monkeypatch.setattr("omnigent.onboarding.secrets.load_secret", {"copilot": "stored"}.get)
    assert _acp(command, {"PATH": "/bin", **inherited}) == {
        "PATH": "/bin",
        **inherited,
        **added,
    }


@pytest.mark.parametrize(
    ("model", "vision"), [("large", "true"), ("small", None), ("unknown", None)]
)
def test_a_routed_copilot_cli_agent_gets_the_provider_environment(
    monkeypatch: pytest.MonkeyPatch, model: str, vision: str | None
) -> None:
    entries = tuple({**entry, "default": entry["id"] == model} for entry in MODELS)
    for name, value in provider_handoff_env(copilot_route(BASE_URL, KEY, entries)).items():
        monkeypatch.setenv(name, value)
    inherited = {
        "PATH": "/bin",
        "COPILOT_PROVIDER_BEARER_TOKEN": "other",
        "COPILOT_PROVIDER_VISION": "true",
        "COPILOT_PROVIDERS_CONFIG": "/home/user/providers.json",
    }
    env = _acp("copilot --acp", inherited)
    assert env["PATH"] == "/bin"
    assert env["COPILOT_PROVIDER_BASE_URL"] == BASE_URL
    assert env["COPILOT_PROVIDER_API_KEY"] == KEY
    assert env["COPILOT_MODEL"] == model
    assert env.get("COPILOT_PROVIDER_VISION") == vision
    # A provider the user configured elsewhere cannot take precedence over the connection.
    assert "COPILOT_PROVIDER_BEARER_TOKEN" not in env
    assert "COPILOT_PROVIDERS_CONFIG" not in env


@pytest.mark.parametrize(
    ("command", "refusal"),
    [
        ("other-agent acp", "can't use. Start a new session with another agent"),
        ("./copilot --acp", "looked up in the workspace"),
        ("tools/copilot --acp", "looked up in the workspace"),
    ],
)
def test_a_routed_acp_agent_that_is_not_the_hosts_copilot_is_not_started(
    monkeypatch: pytest.MonkeyPatch, command: str, refusal: str
) -> None:
    monkeypatch.delenv(PROVIDER_ENV, raising=False)
    assert _acp(command, {"PATH": "/bin"}) == {"PATH": "/bin"}

    for name, value in _handoff().items():
        monkeypatch.setenv(name, value)
    with pytest.raises(CopilotProviderError, match=refusal):
        _acp(command, {"PATH": "/bin"})


@pytest.mark.parametrize("option", ["--model auto", "--model=Auto"])
def test_a_routed_copilot_cli_agent_is_not_started_on_its_own_auto(
    monkeypatch: pytest.MonkeyPatch, option: str
) -> None:
    """The option outranks ``COPILOT_MODEL``: the CLI would ask the person's GitHub account."""
    command = f"copilot --acp {option}"
    monkeypatch.delenv(PROVIDER_ENV, raising=False)
    assert _acp(command, {"PATH": "/bin"}) == {"PATH": "/bin"}

    for name, value in _handoff().items():
        monkeypatch.setenv(name, value)
    with pytest.raises(CopilotProviderError, match=r"option --model [aA]uto could bypass"):
        _acp(command, {})
    assert _acp(f"{command} --model small", {})["COPILOT_PROVIDER_API_KEY"] == KEY

    listed = copilot_route(BASE_URL, KEY, (*MODELS, {"id": option[-4:]}))
    for name, value in provider_handoff_env(listed).items():
        monkeypatch.setenv(name, value)
    assert _acp(command, {})["COPILOT_PROVIDER_API_KEY"] == KEY


def test_a_routed_copilot_with_a_full_path_is_started(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for name, value in _handoff().items():
        monkeypatch.setenv(name, value)
    program = (tmp_path / "copilot").as_posix()
    assert _acp(f"{program} --acp", {})["COPILOT_PROVIDER_API_KEY"] == KEY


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


class _FakeCliExecutor:
    """The parts of the ACP executor the run-turn wrapper touches."""

    class _Mcp:
        def __init__(self, label: str = "") -> None:
            self.label = label

    def __init__(self) -> None:
        self._config = SimpleNamespace(
            command="copilot --acp", name="Copilot", model=None, default_model=None
        )
        self._argv = ["copilot", "--acp"]
        self._proc: SimpleNamespace | None = None
        self._active_model: str | None = None
        self._mcp = self._Mcp()
        self.spawned: list[str] = []
        self.seen_models: list[str | None] = []
        self.closed = 0

    async def close(self) -> None:
        self.closed += 1
        self._proc = None

    async def _original_run_turn(self, messages, tools, system_prompt, config=None):
        if self._proc is None:
            env = _acp_env(self, {})
            self.spawned.append(env.get("COPILOT_MODEL", ""))
            self.wire_api = env.get("COPILOT_PROVIDER_WIRE_API")
            self._proc = SimpleNamespace(returncode=None)
        self.seen_models.append(config.model if config else None)
        yield "done"

    async def turn(self, model: str | None) -> None:
        run_turn = copilot_routes.wrap_acp_run_turn(type(self)._original_run_turn)
        config = ExecutorConfig(model=model)
        _ = [event async for event in run_turn(self, [], [], "", config)]


_CONNECTION_MODELS = (
    {"id": "azure:gpt-6.2-sol"},
    {"id": "openai:gpt-6.2-sol", "default": True},
)


async def test_a_routed_copilot_cli_agent_starts_on_the_requested_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    route = copilot_route(BASE_URL, KEY, _CONNECTION_MODELS)
    for name, value in provider_handoff_env(route).items():
        monkeypatch.setenv(name, value)
    agent = _FakeCliExecutor()
    await agent.turn("azure:gpt-6.2-sol")
    assert agent.spawned == ["azure:gpt-6.2-sol"]
    assert agent.seen_models == ["azure:gpt-6.2-sol"]


@pytest.mark.parametrize(
    ("requested", "selected", "wire"),
    [
        (None, "openai:gpt-6.2-sol", "responses"),
        ("auto", "openai:gpt-6.2-sol", "responses"),
        ("sonnet", "github-copilot:claude-sonnet-5-5", "completions"),
        ("azure:claude-fable-5-2", "azure:claude-fable-5-2", "responses"),
        ("github-copilot:claude-fable-5.2", "github-copilot:claude-fable-5.2", "completions"),
    ],
)
async def test_a_routed_cli_turn_uses_the_selected_model_and_wire_api(
    monkeypatch: pytest.MonkeyPatch, requested: str | None, selected: str, wire: str
) -> None:
    models = (
        {"id": "openai:gpt-6.2-sol", "default": True, "wire_api": "responses"},
        {"id": "github-copilot:claude-sonnet-5-5", "wire_api": "chat"},
    )
    for name, value in provider_handoff_env(copilot_route(BASE_URL, KEY, models)).items():
        monkeypatch.setenv(name, value)
    agent = _FakeCliExecutor()
    await agent.turn(requested)
    assert agent.spawned == agent.seen_models == [selected]
    assert agent.wire_api == wire


async def test_a_model_change_restarts_the_agent_on_the_new_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    route = copilot_route(BASE_URL, KEY, _CONNECTION_MODELS)
    for name, value in provider_handoff_env(route).items():
        monkeypatch.setenv(name, value)
    agent = _FakeCliExecutor()
    await agent.turn("azure:gpt-6.2-sol")
    await agent.turn("azure:gpt-6.2-sol")
    assert (agent.closed, agent.spawned) == (0, ["azure:gpt-6.2-sol"])
    first_mcp = agent._mcp
    await agent.turn("openai:gpt-6.2-sol")
    assert (agent.closed, agent.spawned[-1]) == (1, "openai:gpt-6.2-sol")
    assert agent._mcp is not first_mcp


async def test_an_unrouted_copilot_cli_turn_is_untouched(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(PROVIDER_ENV, raising=False)
    agent = _FakeCliExecutor()
    await agent.turn("anything")
    await agent.turn("auto")
    assert agent.seen_models == ["anything", "auto"]
    assert agent.closed == 0


def test_the_model_matches_the_connection_under_another_spelling() -> None:
    route = copilot_route(
        "https://gateway.example.test/v1",
        "key",
        (
            {"id": "github-copilot:claude-haiku-5-5", "default": True},
            {"id": "github-copilot:claude-sonnet-5-5"},
        ),
    )
    assert route_model(route, "claude-sonnet-5-5") == "github-copilot:claude-sonnet-5-5"
    assert route_model(route, "sonnet") == "github-copilot:claude-sonnet-5-5"
    assert route_model(route, "sonnet[1m]") == "github-copilot:claude-sonnet-5-5"
    assert (
        route_model(route, "github-copilot:claude-sonnet-5-5")
        == "github-copilot:claude-sonnet-5-5"
    )
    assert route_model(route, "gpt-9") == "gpt-9"


@pytest.mark.parametrize(
    "args", ["--cloud", "--resume=abc", "-s --config-dir /tmp/other", "--port=1", "--added-later"]
)
def test_a_routed_copilot_cli_agent_refuses_arguments_that_leave_the_connection(
    monkeypatch: pytest.MonkeyPatch, args: str
) -> None:
    command = f"copilot --acp {args}"
    monkeypatch.delenv(PROVIDER_ENV, raising=False)
    assert _acp(command, {"PATH": "/bin"}) == {"PATH": "/bin"}

    for name, value in _handoff().items():
        monkeypatch.setenv(name, value)
    with pytest.raises(copilot_provider.CopilotProviderError, match="in the agent itself or in"):
        _acp(command, {"PATH": "/bin"})
