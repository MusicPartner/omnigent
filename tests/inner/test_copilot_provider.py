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
    PreparedRoute,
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
    tmp_path: Path,
    command: str,
    ref: str | None,
    host_env: dict[str, str],
    inherited: dict[str, str],
    added: dict[str, str],
) -> None:
    _only_sign_in(monkeypatch, tmp_path, {"github_token_ref": ref} if ref else {}, host_env)
    assert _acp(command, {"PATH": "/bin", **inherited}) == {
        "PATH": "/bin",
        **inherited,
        **added,
    }


ENTERPRISE = "github.example.com"
STORED = {"github_token_ref": "keychain:copilot"}


def _only_sign_in(
    monkeypatch: pytest.MonkeyPatch, home: Path, settings: dict[str, str], environ: dict[str, str]
) -> None:
    """This host has the ``copilot:`` *settings* and the variables *environ*, no other sign-in."""
    names = ("COPILOT_GITHUB_TOKEN", "GH_TOKEN", "GITHUB_TOKEN", "UNSET_TOKEN", "COPILOT_GH_HOST")
    for name in (*names, PROVIDER_ENV):
        monkeypatch.delenv(name, raising=False)
    for name, value in environ.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("OMNIGENT_CONFIG_HOME", str(home))
    (home / "config.yaml").write_text(json.dumps({"copilot": settings}), encoding="utf-8")
    monkeypatch.setattr("omnigent.onboarding.secrets.load_secret", {"copilot": "stored"}.get)
    monkeypatch.setattr(
        "omnigent.onboarding.copilot_auth.gh_cli_github_token", lambda host=None: None
    )


def _signed_in(env: dict[str, str]) -> tuple[str | None, str | None]:
    """The token and host the Copilot program takes from *env*."""
    names = ("COPILOT_GITHUB_TOKEN", "GH_TOKEN", "GITHUB_TOKEN")
    token = next((env[name] for name in names if env.get(name)), None)
    return token, env.get("COPILOT_GH_HOST")


@pytest.mark.parametrize(
    ("settings", "environ", "expected"),
    [
        ({}, {}, (None, None)),
        (STORED, {}, ("stored", None)),
        ({**STORED, "github_host": ENTERPRISE}, {}, ("stored", ENTERPRISE)),
        (STORED, {"COPILOT_GH_HOST": ENTERPRISE}, ("stored", ENTERPRISE)),
        (
            {**STORED, "github_host": ENTERPRISE},
            {"COPILOT_GH_HOST": "other.example.com"},
            ("stored", ENTERPRISE),
        ),
        # The program's own login is then looked up for this host.
        ({"github_host": ENTERPRISE}, {}, (None, ENTERPRISE)),
        ({}, {"COPILOT_GH_HOST": ENTERPRISE}, (None, ENTERPRISE)),
        (STORED, {"COPILOT_GITHUB_TOKEN": "t1", "GH_TOKEN": "t2"}, ("stored", None)),
        ({"github_host": ENTERPRISE}, {"GH_TOKEN": "t2"}, ("t2", ENTERPRISE)),
    ],
)
def test_the_three_copilots_sign_in_alike(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    settings: dict[str, str],
    environ: dict[str, str],
    expected: tuple[str | None, str | None],
) -> None:
    from omnigent.inner.terminal import terminal_pane_environment
    from omnigent.runtime.workflow import _build_copilot_spawn_env
    from omnigent.spec.types import AgentSpec, ExecutorSpec

    _only_sign_in(monkeypatch, tmp_path, settings, environ)
    native = "copilot-native"
    launch = copilot_routes.native_launch_contribution(
        LaunchRequest(LaunchStage.NATIVE_SESSION, native, native, None, {})
    )
    assert launch is not None
    pane = terminal_pane_environment(
        inherit_env=True, env=launch.env, env_unset=sorted(launch.env_unset)
    )
    spec = AgentSpec(
        spec_version=1,
        name="test-copilot",
        executor=ExecutorSpec(type="omnigent", config={"harness": "copilot"}),
    )
    sdk = _build_copilot_spawn_env(spec)
    sdk_host = sdk.get("HARNESS_COPILOT_GITHUB_HOST") or os.environ.get("COPILOT_GH_HOST")

    assert _signed_in(_acp("copilot --acp", {"PATH": "/bin"})) == expected
    assert _signed_in(pane) == expected
    assert (sdk.get("HARNESS_COPILOT_GITHUB_TOKEN"), sdk_host) == expected


def test_an_acp_agents_own_token_goes_to_the_configured_host(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _only_sign_in(monkeypatch, tmp_path, {**STORED, "github_host": ENTERPRISE}, {})
    env = _acp("copilot --acp", {"GH_TOKEN": "own"})
    assert _signed_in(env) == ("own", ENTERPRISE)


def test_a_routed_copilot_gets_no_github_sign_in(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _only_sign_in(monkeypatch, tmp_path, {**STORED, "github_host": ENTERPRISE}, {})
    native = "copilot-native"
    launch = copilot_routes.native_launch_contribution(
        LaunchRequest(LaunchStage.NATIVE_SESSION, native, native, None, _handoff())
    )
    for name, value in _handoff().items():
        monkeypatch.setenv(name, value)
    assert launch is not None
    assert _signed_in(dict(launch.env)) == (None, None)
    assert _signed_in(_acp("copilot --acp", {"PATH": "/bin"})) == (None, None)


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


_ROUTER_URL = "https://gateway.example.com/v1/model-router"
_MAI = "github-copilot:mai-code-2-flash"
_GEMINI = "github-copilot:gemini-4-neon"
_CLAUDE = "github-copilot:claude-sonnet-5-5"
_ROUTER_MODELS = (
    {"id": _MAI, "wire_api": "chat"},
    {"id": _GEMINI, "wire_api": "chat"},
    {"id": "openai:gpt-6.2-sol", "wire_api": "responses"},
    {"id": "openai:gpt-6-luna"},
    {"id": "github-copilot:gpt-6-luna"},
    {"id": _CLAUDE, "wire_api": "chat"},
    {"id": "azure:claude-fable-5-2", "wire_api": "responses"},
)
# Model and its API on the model router; the last two are not on the connection.
_ROUTER_APIS = [
    (_MAI, "responses"),
    (_GEMINI, "responses"),
    ("openai:gpt-6.2-sol", "responses"),
    ("openai:gpt-6-luna", "responses"),
    (_CLAUDE, "completions"),
    ("azure:claude-fable-5-2", "responses"),
    ("gemini-4-carbon", "responses"),
    ("github-copilot:claude-opus-9", "completions"),
]


def _router_route(
    model: str, url: str = _ROUTER_URL, *, headers: tuple[tuple[str, str], ...] = ()
) -> PreparedRoute:
    """The connection's route as a harness reads it, with *model* as its default when listed."""
    entries = tuple({**entry, "default": entry["id"] == model} for entry in _ROUTER_MODELS)
    route = provider_from_env(provider_handoff_env(copilot_route(url, KEY, entries, headers)))
    assert route is not None
    return route


@pytest.mark.parametrize("harness", ["copilot-native", "acp"])
@pytest.mark.parametrize("parent_is_claude", [True, False], ids=["claude-parent", "gpt-parent"])
async def test_copilot_cli_router_uses_separate_wires_for_parent_and_child(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    harness: str,
    parent_is_claude: bool,
) -> None:
    import tempfile

    from omnigent._fork.copilot_task_model_hook import task_model_override
    from omnigent.harnesses.copilot_native import bridge

    gpt = "github-copilot:gpt-6-luna"
    parent, child = (_CLAUDE, gpt) if parent_is_claude else (gpt, _CLAUDE)
    parent_wire, child_wire = (
        ("completions", "responses") if parent_is_claude else ("responses", "completions")
    )
    url = f"{_ROUTER_URL}/agent-1" if harness == "acp" else _ROUTER_URL
    route = _router_route(parent, url)
    handoff = provider_handoff_env(route)
    executor = SimpleNamespace(
        _config=SimpleNamespace(command="copilot --acp"),
        _argv=["copilot", "--acp"],
        _os_env=None,
    )
    if harness == "acp":
        monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
        for name, value in handoff.items():
            monkeypatch.setenv(name, value)
        env = _acp_env(executor, {})
        launch = copilot_routes.wrap_acp_launch(lambda _executor, _env: ("copilot", ["--acp"]))
        _, args = launch(executor, tuple(env))
        assert args[:3] == ["--acp", "--model", env["COPILOT_MODEL"]]
    else:
        monkeypatch.setattr(bridge, "_BRIDGE_ROOT", tmp_path)
        contribution = copilot_routes.native_launch_contribution(
            LaunchRequest(LaunchStage.NATIVE_SESSION, harness, harness, "fixture-session", handoff)
        )
        assert contribution is not None
        env, args = contribution.env, contribution.args
    selected = f"omnigent-{parent_wire}/{parent}"
    assert list(args)[list(args).index("--model") + 1] == env["COPILOT_MODEL"] == selected
    assert env["COPILOT_PROVIDER_WIRE_API"] == parent_wire
    assert env["COPILOT_PROVIDER_API_KEY"] == KEY
    assert all(KEY not in arg for arg in args)

    path = Path(env["COPILOT_PROVIDERS_CONFIG"])
    text = path.read_text(encoding="utf-8")
    assert KEY not in text
    config = json.loads(text)
    providers = {provider["name"]: provider for provider in config["providers"]}
    models = {model["id"]: model["provider"] for model in config["models"]}
    assert (providers[models[parent]]["wireApi"], providers[models[child]]["wireApi"]) == (
        parent_wire,
        child_wire,
    )
    for provider in providers.values():
        assert provider["baseUrl"] == url
        assert "apiKey" not in provider
        assert "COPILOT_PROVIDER_API_KEY" in provider["apiKeyCommand"]
    assert route_model(route, selected) == parent

    plugin_dir = Path(args[args.index("--plugin-dir") + 1])
    manifest = json.loads((plugin_dir / "plugin.json").read_text(encoding="utf-8"))
    hooks = json.loads((plugin_dir / manifest["hooks"]).read_text(encoding="utf-8"))["hooks"]
    assert list(hooks) == ["preToolUse"]
    target = f"omnigent-{child_wire}/{child}"
    task_args = {"model": child, "prompt": "Read the summary."}
    for args_payload in (task_args, json.dumps(task_args)):
        assert task_model_override({"toolName": "task", "toolArgs": args_payload}, path) == {
            "modifiedArgs": {**task_args, "model": target}
        }
    for name, model in (("task", target), ("task", "not-on-the-connection"), ("read", child)):
        assert not task_model_override({"toolName": name, "toolArgs": {"model": model}}, path)

    if harness == "acp":

        async def close_process(_executor: Any) -> None:
            assert path.is_file()

        await copilot_routes.wrap_acp_close(close_process)(executor)
        assert not path.exists()


@pytest.mark.parametrize("case", ["native-header", "acp-header", "acp-sandbox"])
def test_copilot_router_keeps_legacy_launch_when_a_providers_file_is_unsafe(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, case: str
) -> None:
    import tempfile

    from omnigent.harnesses.copilot_native import bridge
    from omnigent.inner.datamodel import OSEnvSandboxSpec

    monkeypatch.setattr(bridge, "_BRIDGE_ROOT", tmp_path)
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    sandbox = SimpleNamespace(sandbox=OSEnvSandboxSpec()) if case == "acp-sandbox" else None
    secret = "fixture-virtual-token"
    header = "X-Archestra-Virtual-Key"
    headers = ((header, secret),) if sandbox is None else ()
    handoff = provider_handoff_env(_router_route(_CLAUDE, headers=headers))
    if case.startswith("acp-"):
        for name, value in handoff.items():
            monkeypatch.setenv(name, value)
        executor = SimpleNamespace(
            _config=SimpleNamespace(command="copilot --acp"),
            _argv=["copilot", "--acp"],
            _os_env=sandbox,
        )
        env = _acp_env(executor, {})
        launch = copilot_routes.wrap_acp_launch(lambda _executor, _env: ("copilot", ["--acp"]))
        _, args = launch(executor, tuple(env))
        assert args == ["--acp"]
    else:
        contribution = copilot_routes.native_launch_contribution(
            LaunchRequest(
                LaunchStage.NATIVE_SESSION, "copilot-native", "copilot-native", "fixture", handoff
            )
        )
        assert contribution is not None
        env, args = contribution.env, contribution.args
    assert env["COPILOT_MODEL"] == _CLAUDE
    assert env["COPILOT_PROVIDER_WIRE_API"] == "completions"
    assert env.get("COPILOT_PROVIDER_HEADERS") == (f"{header}: {secret}" if headers else None)
    assert "COPILOT_PROVIDERS_CONFIG" not in env
    assert all(secret not in arg for arg in args)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(("model", "api"), _ROUTER_APIS)
async def test_the_sdk_calls_a_router_model_over_its_api(
    routed_sdk_creates: list[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
    model: str,
    api: str,
) -> None:
    for name, value in provider_handoff_env(_router_route(model)).items():
        monkeypatch.setenv(name, value)
    kwargs = await _routed_session(routed_sdk_creates, model)
    assert kwargs["inference"]["providers"][0]["wire_api"] == api


def test_another_gateway_keeps_the_entry_s_api() -> None:
    route = _router_route(_MAI, BASE_URL)
    assert cli_provider_env(route, _MAI)["COPILOT_PROVIDER_WIRE_API"] == "completions"
    assert cli_provider_env(route, _GEMINI)["COPILOT_PROVIDER_WIRE_API"] == "completions"
