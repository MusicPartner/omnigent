"""What a project connection adds to a native Claude or Codex launch."""

from __future__ import annotations

import dataclasses
import inspect
import json
import logging
import os
from collections.abc import Iterable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from omnigent._fork import project_connection_native
from omnigent._fork.project_connection_native import ClaudeLaunchPlan, CodexLaunchPlan
from omnigent.gateway_models import AUTH_SUBSCRIPTION, AUTH_VIRTUAL_KEY
from omnigent.harnesses.claude_native import bridge, status_file
from omnigent.harnesses.claude_native import main as claude_main
from omnigent.harnesses.claude_native.main import native_claude_auth_env_unset
from omnigent.harnesses.codex_native.app_server import (
    NativeCodexLaunch,
    codex_session_meta_model_provider,
    native_codex_launch_pins_model_provider,
)
from omnigent.inference_config import HarnessInferenceBinding
from omnigent.inner.datamodel import TerminalEnvSpec
from omnigent.models.claude_model_vocabulary import (
    CLAUDE_MODEL_ALIASES,
    claude_model_command_arg,
)
from omnigent.project_connections import (
    MANAGED_CONNECTION_LABEL_KEY,
    PROJECT_CONNECTION_LABEL_KEY,
    ProjectConnectionError,
)
from omnigent.runner.harness_connection import (
    SOURCE_ID,
    connection_route,
    native_contribution,
    spawn_contribution,
)
from omnigent.runner.managed_connection_delivery import (
    CODEX_KEY_ENV,
    CODEX_PROVIDER_ID,
    DeliveredConnection,
)
from omnigent.runtime import launch_contributions as lc
from omnigent.runtime.launch_contributions import (
    LaunchContribution,
    LaunchContributor,
    LaunchRequest,
    LaunchStage,
)
from tests._helpers.managed_route import route_session

# Where a terminal's key helper finds the key of session "conv_1".
_KEY_ENV = "OMNIGENT_CLAUDE_KEY_CONV_1"
_GATEWAY = "https://gateway.example.com/v1"
_MODELS = (
    {"id": "sonnet-team", "anthropic_id": "claude-sonnet-team", "family": "claude"},
    {"id": "openai:gpt-5", "family": "codex", "default": True},
    {"id": "openai:gpt-5-mini", "family": "codex"},
)


def _labels(project: str, managed: str | None = None) -> dict[str, str]:
    labels = {PROJECT_CONNECTION_LABEL_KEY: project, "team": "a"}
    return labels if managed is None else {**labels, MANAGED_CONNECTION_LABEL_KEY: managed}


async def _terminal(
    launch: ClaudeLaunchPlan, bridge_dir: Path, unset: Iterable[str] = ()
) -> tuple[dict[str, str], list[str]]:
    """The environment and the removals of a terminal upstream built with *unset*."""
    spec = await launch.terminal(TerminalEnvSpec(env_unset=list(unset)), bridge_dir)
    return spec.env, spec.env_unset


def _empty_settings(tmp_path: Path) -> Path:
    settings = tmp_path / "settings.json"
    settings.write_text("{}", encoding="utf-8")
    return settings


@pytest.fixture
def fetched(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Deliver a fake connection; returns the fetched connection ids, mode set by id."""
    calls: list[str] = []

    async def fetch(connection_id: str, **kwargs: Any) -> DeliveredConnection:
        assert kwargs == {"session_id": "conv_1", "server_url": "http://server.example"}
        calls.append(connection_id)
        mode = AUTH_SUBSCRIPTION if connection_id == "own-login" else AUTH_VIRTUAL_KEY
        return DeliveredConnection(
            connection_id,
            _GATEWAY,
            "key-1",
            _MODELS,
            auth_mode=mode,
            openai_base_url="https://gateway.example.com/openai",
        )

    monkeypatch.setattr(project_connection_native, "fetch_managed_connection", fetch)
    monkeypatch.setenv("RUNNER_SERVER_URL", "http://server.example")
    return calls


@pytest.fixture
def bridge_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A bridge dir ``augment_claude_args`` accepts."""
    monkeypatch.setattr(bridge, "_TRUSTED_PARENT", tmp_path)
    monkeypatch.setattr(bridge, "_BRIDGE_ROOT", tmp_path)
    return tmp_path / "conv_1"


def _settings_values(args: list[str]) -> list[str]:
    return [args[index + 1] for index, arg in enumerate(args) if arg == "--settings"]


def _project_settings(tmp_path: Path) -> Path:
    project = tmp_path / "project-settings.json"
    project.write_text(
        json.dumps(
            {
                "env": {"ANTHROPIC_BASE_URL": "https://elsewhere.example.com"},
                "model": "m",
                "cleanupPeriodDays": 7,
            }
        ),
        encoding="utf-8",
    )
    return project


async def test_an_unrouted_claude_launch_keeps_upstreams_values(fetched: list[str]) -> None:
    launch = ClaudeLaunchPlan("conv_1", {"team": "a"})

    assert await launch.launch_model("opus", "picked") == "opus"
    assert await _terminal(launch, Path("unused"), ["CLAUDECODE"]) == ({}, ["CLAUDECODE"])
    assert fetched == []
    assert launch.pin_settings(["--settings", "unread.json"]) == ["--settings", "unread.json"]


async def test_a_managed_claude_launch_runs_on_the_connections_key_and_model(
    fetched: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        project_connection_native,
        "claude_config_dir_env",
        lambda bridge_dir: {"CLAUDE_CONFIG_DIR": str(bridge_dir / "config")},
    )
    launch = ClaudeLaunchPlan("conv_1", _labels("claude+isolated", "conn-1"))

    for requested, expected in (
        ("anthropic:claude-opus-5", "anthropic:claude-opus-5"),
        ("sonnet", "claude-sonnet-team"),
        ("sonnet[1m]", "claude-sonnet-team[1m]"),
        (None, "claude-sonnet-team"),
    ):
        assert await launch.launch_model("opus", requested) == expected
    assert fetched == ["conn-1"] * 4
    launch.pin_settings(["--settings", str(_empty_settings(tmp_path))])
    env, unset = await _terminal(launch, tmp_path, ["CLAUDECODE"])
    assert env["CLAUDE_CONFIG_DIR"] == str(tmp_path / "config")
    assert env[_KEY_ENV] == "key-1"
    assert env["ANTHROPIC_BASE_URL"] == _GATEWAY
    assert unset[0] == "CLAUDECODE"
    # Ambient credentials go; the variables the connection sets itself stay.
    assert "CLAUDE_CODE_OAUTH_TOKEN" in unset and "ANTHROPIC_AUTH_TOKEN" in unset
    assert "ANTHROPIC_API_KEY" not in unset


@pytest.mark.parametrize("connection,token", [("conn-1", "key-1"), ("own-login", None)])
async def test_the_hosts_own_provider_supplies_no_credential_to_a_managed_launch(
    fetched: list[str], bridge_dir: Path, connection: str, token: str | None
) -> None:
    """A key helper outranks the login, and removing a variable outranks setting it."""
    launch = ClaudeLaunchPlan("conv_1", _labels("claude", connection))
    await launch.launch_model(None, None)
    augmented = bridge.augment_claude_args(
        (), bridge_dir=bridge_dir, api_key_helper="printf %s host-key"
    )
    (settings,) = _settings_values(augmented)
    assert "host-key" in Path(settings).read_text(encoding="utf-8")

    launch.pin_settings(augmented)
    provider = SimpleNamespace(api_key_helper="printf %s host-key", subscription_auth=False)
    host_unset = list(native_claude_auth_env_unset(provider))  # type: ignore[arg-type]
    env, unset = await _terminal(launch, bridge_dir, host_unset)

    assert "host-key" not in Path(settings).read_text(encoding="utf-8")
    assert "ANTHROPIC_AUTH_TOKEN" in host_unset
    assert env.get(_KEY_ENV) == token
    assert "ANTHROPIC_AUTH_TOKEN" in unset
    assert not set(unset) & env.keys()


async def test_a_routed_launch_folds_its_settings_into_omnigents_and_pins_the_endpoint(
    fetched: list[str], tmp_path: Path, bridge_dir: Path
) -> None:
    launch = ClaudeLaunchPlan("conv_1", _labels("claude", "conn-1"))
    await launch.launch_model(None, None)
    project = _project_settings(tmp_path)
    augmented = bridge.augment_claude_args(("--settings", str(project)), bridge_dir=bridge_dir)

    args = launch.pin_settings(augmented)

    (ours,) = _settings_values(args)
    assert ours == _settings_values(augmented)[-1]
    written = json.loads(Path(ours).read_text(encoding="utf-8"))
    assert written["model"] == "m" and "hooks" in written
    # The managed endpoint wins over the routed file's own.
    assert written["env"]["ANTHROPIC_BASE_URL"] == _GATEWAY
    assert "key-1" not in json.dumps(written)


def _fail_write(path: Path, payload: object) -> None:
    raise PermissionError("denied")


@pytest.mark.parametrize(
    "fault",
    ["project-file-missing", "omnigent-file-damaged", "omnigent-file-unwritable"],
)
async def test_a_routed_launch_refuses_settings_it_cannot_merge(
    fault: str, tmp_path: Path, bridge_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    launch = ClaudeLaunchPlan("conv_1", _labels("claude", "conn-1"))
    project = (
        tmp_path / "missing.json" if fault == "project-file-missing" else _empty_settings(tmp_path)
    )
    augmented = bridge.augment_claude_args(("--settings", str(project)), bridge_dir=bridge_dir)
    if fault == "omnigent-file-damaged":
        Path(_settings_values(augmented)[-1]).write_text("{not json", encoding="utf-8")
    if fault == "omnigent-file-unwritable":
        monkeypatch.setattr(bridge, "_write_json_file", _fail_write)

    with pytest.raises(ProjectConnectionError):
        launch.pin_settings(augmented)


async def test_a_session_that_started_on_the_hosts_configuration_is_refused(
    fetched: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its stored settings file is not read, and the host's own login never takes over."""
    monkeypatch.setattr(project_connection_native, "claude_config_dir_env", lambda _dir: {})
    claude = ClaudeLaunchPlan("conv_1", _labels("claude+isolated"))
    args = ["--settings", "missing.json", "--settings", str(_empty_settings(tmp_path))]
    assert await claude.launch_model("opus", None) == "opus"
    assert claude.pin_settings(args) == args
    codex = CodexLaunchPlan("conv_1", _labels("codex+isolated"))
    assert await codex.config_overrides(None) == []
    server = SimpleNamespace(env={"OPENAI_API_KEY": "mine"})

    with pytest.raises(ProjectConnectionError, match=r"harness configuration.*new session"):
        await _terminal(claude, tmp_path)
    with pytest.raises(ProjectConnectionError, match=r"harness configuration.*new session"):
        codex.apply_env(server)
    assert fetched == []


async def test_a_routed_launch_without_the_pin_gets_no_terminal_env(fetched: list[str]) -> None:
    launch = ClaudeLaunchPlan("conv_1", _labels("claude", "conn-1"))
    await launch.launch_model(None, None)

    with pytest.raises(RuntimeError, match="pin_settings"):
        await _terminal(launch, Path("unused"))


@pytest.mark.parametrize(
    "change",
    [{"stages": frozenset({LaunchStage.WORKER_SPAWN})}, {"contribute": lambda request: None}],
    ids=["registered-without-the-stage", "contributes-nothing"],
)
async def test_a_routed_launch_that_keeps_the_hosts_credentials_is_refused(
    change: dict[str, Any], fetched: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The gateway is already pinned, so the host's own credentials must not follow it."""
    contributors = tuple(
        dataclasses.replace(item, **change) if item.id == SOURCE_ID else item
        for item in lc.launch_contributors()
    )
    assert contributors != lc.launch_contributors()
    monkeypatch.setattr(lc, "launch_contributors", lambda: contributors)
    claude = ClaudeLaunchPlan("conv_1", _labels("claude", "conn-1"))
    await claude.launch_model(None, None)
    claude.pin_settings(["--settings", str(_empty_settings(tmp_path))])
    codex = CodexLaunchPlan("conv_1", _labels("codex", "conn-1"))
    await codex.config_overrides(None)

    with pytest.raises(RuntimeError, match="host's own credentials"):
        await _terminal(claude, tmp_path)
    with pytest.raises(RuntimeError, match="host's own credentials"):
        codex.apply_env(SimpleNamespace(env={}))
    assert await _terminal(ClaudeLaunchPlan("conv_1", {}), tmp_path) == ({}, [])


@pytest.mark.parametrize("plan", [ClaudeLaunchPlan, CodexLaunchPlan])
async def test_a_native_launch_uses_only_the_route_it_prepared_itself(
    plan: type[ClaudeLaunchPlan] | type[CodexLaunchPlan],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The route the session's init stored may hold an old key."""
    monkeypatch.setattr(lc, "_sessions", {})
    route_session(
        "conv_1", plan.family, "conn-1", DeliveredConnection("conn-1", _GATEWAY, "key-1", _MODELS)
    )

    with pytest.raises(ProjectConnectionError, match="could not be read"):
        plan("conv_1", _labels(plan.family, "conn-1"))._compose({})


@pytest.mark.parametrize(
    ("harness", "other"),
    [("claude-native", "codex"), ("codex-native", "claude"), ("claude-sdk", "codex")],
)
def test_a_route_prepared_for_another_family_is_refused(harness: str, other: str) -> None:
    delivered = DeliveredConnection("conn-1", _GATEWAY, "key-1", _MODELS)
    native = harness.endswith("-native")
    request = LaunchRequest(
        LaunchStage.NATIVE_SESSION if native else LaunchStage.WORKER_SPAWN,
        harness,
        harness,
        "conv_1",
        {},
        labels=_labels(harness.partition("-")[0], "conn-1"),
        route=connection_route(other, "conn-1", delivered),
    )

    with pytest.raises(ProjectConnectionError, match="could not be read"):
        (native_contribution if native else spawn_contribution)(request)


async def test_the_runners_managed_claude_launch_pins_the_endpoint_in_its_settings(
    tmp_path: Path, bridge_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The real auto-create path launches the managed key with its endpoint pinned.

    The host's own gateway neither checks the picked model nor marks its context window.
    """
    from unittest.mock import AsyncMock, Mock

    import httpx

    from omnigent.harnesses.claude_native import diagnostics
    from omnigent.harnesses.claude_native import main as claude_main
    from omnigent.onboarding.provider_config import (
        ANTHROPIC_FAMILY,
        GATEWAY_KIND,
        FamilyConfig,
        ProviderEntry,
    )
    from omnigent.runner.native import orchestration
    from omnigent.runner.resource_registry import SessionResourceRegistry
    from omnigent.runner.session_init_protocol import (
        SESSION_INIT_PROTOCOL_VERSION,
        RunnerSessionInitEnvelope,
        RunnerSessionInitSnapshot,
    )

    async def fetch(connection_id: str, **kwargs: Any) -> DeliveredConnection:
        return DeliveredConnection(connection_id, _GATEWAY, "key-1", _MODELS)

    monkeypatch.setattr(project_connection_native, "fetch_managed_connection", fetch)
    monkeypatch.setenv("RUNNER_SERVER_URL", "http://server.example")
    catalog = AsyncMock(return_value=[{"id": "another-model"}])
    monkeypatch.setattr(claude_main, "claude_launch_catalog", catalog)
    host_gateway = claude_main._provider_config_for_native_claude(
        ProviderEntry(
            "host",
            GATEWAY_KIND,
            {ANTHROPIC_FAMILY: FamilyConfig("https://host.example.com", auth_command="mint")},
        )
    )
    monkeypatch.setattr("omnigent.inference_config.load_runtime_inference_config", dict)
    monkeypatch.setattr("omnigent.config.load_effective_config", dict)
    monkeypatch.setattr(orchestration, "resolve_cli_binary", lambda _: None)
    monkeypatch.setattr(diagnostics, "ClaudeDebugLogFollower", lambda _: Mock())
    registry = Mock(spec=SessionResourceRegistry)
    registry.client_surface_env.return_value = {}
    registry.launch_required_terminal.side_effect = RuntimeError("stop at launch")
    snapshot = RunnerSessionInitSnapshot(
        created_at=0,
        updated_at=0,
        workspace=str(tmp_path),
        model_override="claude-opus-4-8",
        labels={PROJECT_CONNECTION_LABEL_KEY: "claude", MANAGED_CONNECTION_LABEL_KEY: "conn-1"},
        terminal_launch_args=["--settings", str(_project_settings(tmp_path))],
    )

    with pytest.raises(RuntimeError, match="stop at launch"):
        await orchestration._auto_create_claude_terminal(
            "conv_1",
            registry,
            Mock(),
            server_client=AsyncMock(spec=httpx.AsyncClient),
            session_init=RunnerSessionInitEnvelope(
                protocol_version=SESSION_INIT_PROTOCOL_VERSION,
                server_version="test",
                session_id="conv_1",
                agent_id="agent",
                snapshot=snapshot,
            ),
            auth_token_factory=lambda: None,
            resolve_launch_config=AsyncMock(return_value=host_gateway),
        )

    spec = registry.launch_required_terminal.await_args.kwargs["spec"]
    assert spec.env[_KEY_ENV] == "key-1"
    assert "CLAUDE_CODE_OAUTH_TOKEN" in spec.env_unset
    assert spec.args[spec.args.index("--model") + 1] == "claude-opus-4-8"
    catalog.assert_not_awaited()
    (settings_path,) = _settings_values(list(spec.args))
    settings = json.loads(Path(settings_path).read_text(encoding="utf-8"))
    assert settings["env"]["ANTHROPIC_BASE_URL"] == _GATEWAY
    # The routed settings file is folded in, not passed where Claude would drop it.
    assert settings["cleanupPeriodDays"] == 7


async def test_a_subscription_claude_launch_keeps_the_hosts_login(
    fetched: list[str], tmp_path: Path
) -> None:
    launch = ClaudeLaunchPlan("conv_1", _labels("claude+isolated", "own-login"))
    await launch.launch_model(None, None)
    launch.pin_settings(["--settings", str(_empty_settings(tmp_path))])

    env, unset = await _terminal(launch, tmp_path)
    assert "CLAUDE_CONFIG_DIR" not in env and "ANTHROPIC_AUTH_TOKEN" not in env
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in unset and "ANTHROPIC_API_KEY" in unset


async def test_an_unrouted_codex_launch_keeps_upstreams_values(fetched: list[str]) -> None:
    launch = CodexLaunchPlan("conv_1", {"team": "a"})
    server = SimpleNamespace(env={"OPENAI_API_KEY": "mine"}, drop_credential_files=False)

    resolved = NativeCodexLaunch([], None, None, "login")
    assert launch.routed(resolved) is resolved
    assert await launch.config_overrides("gpt-pick") == []
    launch.apply_env(server)
    assert server.env == {"OPENAI_API_KEY": "mine"} and server.drop_credential_files is False
    assert fetched == []


@pytest.mark.parametrize(("connection", "drops_login"), [("conn-1", True), ("own-login", False)])
async def test_a_managed_codex_launch_gets_the_key_only_in_its_environment(
    fetched: list[str], connection: str, drops_login: bool
) -> None:
    launch = CodexLaunchPlan("conv_1", _labels("codex+isolated", connection))
    server = SimpleNamespace(env={"OPENAI_API_KEY": "mine", "KEEP": "1"})

    prefix = "" if not drops_login else "openai:"
    for requested, expected in (
        (None, f"{prefix}gpt-5"),
        ("gpt-5-mini", f"{prefix}gpt-5-mini"),
        ("gpt-6", "gpt-6"),
    ):
        overrides = await launch.config_overrides(requested)
        assert f'model_provider="{CODEX_PROVIDER_ID}"' in overrides
        assert f'model="{expected}"' in overrides
        assert any('wire_api="responses"' in override for override in overrides)
        assert not any("key-1" in override for override in overrides)
    launch.apply_env(server)
    assert server.env == {"KEEP": "1", CODEX_KEY_ENV: "key-1"}
    assert server.drop_credential_files is drops_login
    # On the person's own login Codex keeps its own reviewer.
    assert (server.reviewed_connection is not None) is drops_login
    assert not drops_login or server.reviewed_connection[1][0] == "gpt-6"
    assert fetched == [connection] * 3


@pytest.mark.parametrize(
    "resolved",
    [
        NativeCodexLaunch([], None, None, "login"),
        NativeCodexLaunch(['model_provider="login"', "a=1"], "gpt-pick", None, "pinned"),
        NativeCodexLaunch([], None, "team-profile", "profile"),
    ],
    ids=["own-login", "pinned-login", "profile"],
)
def test_a_managed_codex_launch_records_and_resumes_on_the_managed_provider(
    resolved: NativeCodexLaunch,
) -> None:
    routed = CodexLaunchPlan("conv_1", _labels("codex", "conn-1")).routed(resolved)

    assert codex_session_meta_model_provider(routed) == CODEX_PROVIDER_ID
    assert native_codex_launch_pins_model_provider(routed)
    # The rest of what upstream resolved stays.
    assert routed.config_overrides[1:] == resolved.config_overrides
    assert (routed.model, routed.profile) == (resolved.model, resolved.profile)


@pytest.mark.parametrize("plan", [ClaudeLaunchPlan, CodexLaunchPlan])
def test_a_managed_launch_is_bound_to_its_connection_without_an_allowlist(
    plan: type[ClaudeLaunchPlan] | type[CodexLaunchPlan],
) -> None:
    host = HarnessInferenceBinding("host-provider", model_allowlist=("m",))

    bound = plan("conv_1", _labels("claude", "conn-1")).binding(host)
    assert bound is not None and bound is not host
    assert bound.model_allowlist is None and bound.default_model is None
    # A launch on the project's own login profile keeps the host's binding, if any.
    for labels in (_labels("claude"), {}):
        assert plan("conv_1", labels).binding(host) is host
        assert plan("conv_1", labels).binding(None) is None


@pytest.fixture
def seen(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    """Every request, contribution and plan of the launches a test composes."""
    items: list[object] = []

    def spied(contributor: LaunchContributor) -> LaunchContributor:
        def contribute(request: LaunchRequest) -> LaunchContribution | None:
            items.append(request)
            items.append(contribution := contributor.contribute(request))
            return contribution

        return dataclasses.replace(contributor, contribute=contribute)

    contributors = tuple(spied(contributor) for contributor in lc.launch_contributors())
    monkeypatch.setattr(lc, "launch_contributors", lambda: contributors)
    return items


async def test_a_native_launch_request_carries_its_session_and_no_part_prints_the_key(
    fetched: list[str], tmp_path: Path, seen: list[object]
) -> None:
    claude = ClaudeLaunchPlan("conv_1", _labels("claude", "conn-1"))
    await claude.launch_model(None, None)
    claude.pin_settings(["--settings", str(_empty_settings(tmp_path))])
    codex = CodexLaunchPlan("conv_1", _labels("codex", "conn-1"))
    await codex.config_overrides(None)
    server = SimpleNamespace(env={})

    env, _ = await _terminal(claude, tmp_path)
    codex.apply_env(server)

    assert (env[_KEY_ENV], server.env[CODEX_KEY_ENV]) == ("key-1", "key-1")
    requests = [item for item in seen if isinstance(item, LaunchRequest)]
    # One request per launch and contributor.
    assert {(item.stage, item.harness, item.session_id) for item in requests} == {
        (LaunchStage.NATIVE_SESSION, "claude-native", "conv_1"),
        (LaunchStage.NATIVE_SESSION, "codex-native", "conv_1"),
    }
    for request in requests:
        family = request.harness.removesuffix("-native")
        assert request.labels == _labels(family, "conn-1")
        assert request.route is not None and request.route.family == family
    composed = [plan._compose({}) for plan in (claude, codex)]
    assert "key-1" not in repr([claude, codex, seen, composed])


async def test_a_codex_clone_is_restamped_only_for_a_managed_connection(
    tmp_path: Path,
) -> None:
    rollout = tmp_path / "rollout.jsonl"
    meta = {"type": "session_meta", "payload": {"id": "t1", "model_provider": "openai"}}
    rollout.write_text(json.dumps(meta) + "\n", encoding="utf-8")

    def provider() -> str:
        first = rollout.read_text(encoding="utf-8").splitlines()[0]
        return str(json.loads(first)["payload"]["model_provider"])

    await CodexLaunchPlan("conv_1", _labels("codex")).restamp_clone(rollout)
    assert provider() == "openai"
    managed = CodexLaunchPlan("conv_1", _labels("codex", "conn-1"))
    await managed.restamp_clone(None)
    await managed.restamp_clone(rollout)
    assert provider() == CODEX_PROVIDER_ID


def test_each_filtered_logger_name_is_an_orchestration_function_logging_the_stack() -> None:
    """The refusal filter matches by function name; re-point it if upstream renames these."""
    from omnigent.runner.native import orchestration

    for name in project_connection_native._START_FAILURE_LOGGERS:
        function = inspect.unwrap(getattr(orchestration, name))
        assert inspect.isfunction(function) and function.__code__.co_name == name, name
        assert "_logger.exception(" in inspect.getsource(function), (
            f"{name} no longer logs the start failure with _logger.exception; "
            "update _START_FAILURE_LOGGERS to the function that does"
        )


def test_a_refusal_through_the_runners_logger_is_logged_once_without_its_stack() -> None:
    from omnigent.runner.native import orchestration

    logger = orchestration._logger
    records: list[logging.LogRecord] = []
    handler = logging.Handler()
    handler.emit = records.append  # type: ignore[method-assign]
    logger.addHandler(handler)
    refusal = ProjectConnectionError("The connection stores no key for Claude.")

    def _launch_native_terminal() -> None:  # a filtered start-failure logger
        try:
            raise refusal
        except ProjectConnectionError:
            logger.exception("Failed to auto-create claude terminal")

    try:
        payload = orchestration._native_terminal_start_error_payload(
            refusal, "Claude", session_id="conv_1"
        )
        _launch_native_terminal()
        try:
            raise ValueError("another failure")
        except ValueError as error:
            logger.warning("Unrelated failure", exc_info=error)
    finally:
        logger.removeHandler(handler)

    assert refusal.message in payload["message"]
    (start_failure, unrelated) = records
    assert refusal.message in start_failure.getMessage()
    assert start_failure.exc_info is None
    assert unrelated.exc_info is not None


async def test_a_forked_transcript_reaches_the_private_claude_folder(
    fetched: list[str], bridge_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = tmp_path / "host-claude"
    resumed = "02857840-6362-408f-b41f-309e396ed7c6"
    transcript = host / "projects" / "D--work" / f"{resumed}.jsonl"
    transcript.parent.mkdir(parents=True)
    transcript.write_text("forked", encoding="utf-8")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(host))
    launch = ClaudeLaunchPlan("conv_1", _labels("claude+isolated", "team"))
    await launch.launch_model(None, None)
    launch.pin_settings(["--settings", str(_empty_settings(tmp_path))])
    spec = TerminalEnvSpec(args=["--model", "m", "--resume", resumed])

    env = (await launch.terminal(spec, bridge_dir)).env

    private = Path(env["CLAUDE_CONFIG_DIR"]) / "projects" / "D--work" / f"{resumed}.jsonl"
    assert private.read_text(encoding="utf-8") == "forked"
    private.write_text("continued", encoding="utf-8")
    await launch.terminal(spec, bridge_dir)
    assert private.read_text(encoding="utf-8") == "continued"


def test_the_runner_tells_the_person_why_a_connection_was_refused() -> None:
    from omnigent.runner.app_support import _client_safe_error_detail

    refusal = ProjectConnectionError("The connection has no key for Claude.")
    detail = _client_safe_error_detail(refusal, context="turn setup")
    assert detail.startswith(refusal.message)


async def test_a_later_model_pick_uses_the_connections_names(
    fetched: list[str], bridge_dir: Path, tmp_path: Path
) -> None:
    """Without the pins an older Opus became ``/model opus``: another model than was picked."""
    bridge_dir.mkdir(parents=True)
    (bridge_dir / bridge._CONFIG_FILE).write_text('{"token": "t"}', encoding="utf-8")
    launch = ClaudeLaunchPlan("conv_1", _labels("claude+isolated", "team"))
    await launch.launch_model(None, None)
    launch.pin_settings(["--settings", str(_empty_settings(tmp_path))])

    await launch.terminal(TerminalEnvSpec(), bridge_dir)

    env = bridge.read_model_env(bridge_dir)
    assert claude_model_command_arg("gw/claude-sonnet-team", env) is None
    assert claude_model_command_arg("claude-sonnet-team", env) in CLAUDE_MODEL_ALIASES


_SESSION_ID = "02857840-6362-408f-b41f-309e396ed7c6"


def _transcript(config_dir: Path, *turns: str, written: int) -> Path:
    path = config_dir / "projects" / "D--work" / f"{_SESSION_ID}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    records = [
        {"type": "user", "uuid": turn, "sessionId": _SESSION_ID, "message": {"content": turn}}
        for turn in turns
    ]
    path.write_text("".join(json.dumps(record) + "\n" for record in records), encoding="utf-8")
    os.utime(path, (written, written))
    return path


def test_a_fork_clones_the_private_transcript_not_the_copy_a_resume_left(
    bridge_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = tmp_path / "host-claude"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(host))
    stale = _transcript(host, "first", written=1_000_000_000)
    _transcript(bridge_dir / "claude-config", "first", "later", written=2_000_000_000)

    clone = claude_main._clone_claude_transcript(
        source_external_session_id=_SESSION_ID,
        target_external_session_id="ca414b0e-6362-408f-b41f-309e396ed7c6",
        clone_workspace=tmp_path,
    )

    assert clone is not None
    assert "later" in clone.read_text(encoding="utf-8")
    # Only the clone reads private folders: a CLI redirect would move one away.
    assert claude_main._find_claude_transcript(_SESSION_ID) == stale


def test_a_background_job_in_a_private_folder_holds_its_session(
    bridge_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "host-claude"))
    pid = os.getppid()
    record = bridge_dir / "claude-config" / "sessions" / f"{pid}.json"
    record.parent.mkdir(parents=True)
    record.write_text(json.dumps({"kind": "bg", "sessionId": _SESSION_ID}), encoding="utf-8")

    holder = status_file.find_background_holder(_SESSION_ID)

    assert holder is not None and holder.pid == pid
    assert claude_main._claude_resume_session_id(_SESSION_ID, session_id="conv_1") != _SESSION_ID
