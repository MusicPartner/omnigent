"""The host's Claude auto-compaction window and the guards on the client label."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from omnigent import mcp_disabled_servers
from omnigent._fork import claude_usage, server_runner_settings
from omnigent._fork.central_settings import registry, state
from omnigent._fork.claude_usage import (
    CLAUDE_LABEL_ENV,
    CLAUDE_WINDOW_ENV,
    LABEL_SETTING,
    WINDOW_SETTING,
)
from omnigent.harnesses.claude_native import bridge
from omnigent.harnesses.claude_native import main as claude_main
from omnigent.host import connect
from omnigent.inner.claude_sdk_executor import ClaudeSDKExecutor
from omnigent.onboarding import ambient, harness_install
from omnigent.runner import app as runner_app
from omnigent.runner.managed_connection_delivery import DeliveredConnection
from omnigent.runtime.harnesses.process_manager import _build_harness_spawn_env
from omnigent.runtime.launch_contributions import (
    LaunchRequest,
    LaunchStage,
    wrap_build_spawn_env,
)
from omnigent.spec.types import AgentSpec, ExecutorSpec, ProviderAuth
from tests._helpers.managed_route import forget_sessions, route_session
from tests._helpers.mcp_disabled_servers import isolate_claude_settings
from tests._helpers.providers import isolate_provider_resolution
from tests.inner.test_claude_sdk_executor import _turn_options

LABEL = "omnigent"
CENTRAL_WINDOW = "claude_auto_compact_window"
CENTRAL_LABEL = "claude_client_label"


@pytest.fixture(autouse=True)
def claude_login(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """A host signed in with a Claude subscription, with no other Claude configuration."""
    isolate_claude_settings(monkeypatch, tmp_path)
    monkeypatch.setattr(bridge, "_BRIDGE_ROOT", tmp_path)
    for name in (
        WINDOW_SETTING,
        LABEL_SETTING,
        CLAUDE_WINDOW_ENV,
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_AUTH_TOKEN",
        "ANTHROPIC_BASE_URL",
        CLAUDE_LABEL_ENV,
        "CLAUDE_CODE_OAUTH_TOKEN",
        *claude_main._CLAUDE_TRANSPORT_FLAGS,
        *(setting.env_var for setting in registry.settings()),
    ):
        monkeypatch.delenv(name, raising=False)
    credentials = tmp_path / "credentials.json"
    login = {"claudeAiOauth": {"accessToken": "fixture", "refreshToken": "fixture"}}
    credentials.write_text(json.dumps(login), encoding="utf-8")
    monkeypatch.setattr(ambient, "_claude_credentials_path", lambda: credentials)
    monkeypatch.setattr(harness_install, "harness_cli_logged_in", lambda *_: False)
    claude_usage._warn_once.cache_clear()
    monkeypatch.setattr(state, "_server", None)
    monkeypatch.setattr(state, "_applied", {})
    # The launches under test work here, not in this checkout with its own project settings.
    monkeypatch.setenv("OMNIGENT_RUNNER_WORKSPACE", str(tmp_path / "project"))
    return credentials


def _sdk_worker_env(**built: str) -> dict[str, str]:
    """The environment a claude-sdk worker starts with when upstream built *built*."""
    build = wrap_build_spawn_env(lambda spec, harness, **kwargs: dict(built))
    return _build_harness_spawn_env(build(None, "claude-sdk", session_id="s1"))


def _write_claude_settings(root: Path, source: str, settings: dict[str, Any]) -> None:
    name = "claude-config/settings.json" if source == "user" else "managed/managed-settings.json"
    path = root / name
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(settings), encoding="utf-8")


async def _sdk_settings() -> dict[str, Any]:
    """The ``--settings`` a claude-sdk turn starts the CLI with."""
    options = await _turn_options(ClaudeSDKExecutor())
    return json.loads(options.settings or "{}")


def _native_settings(root: Path) -> dict[str, Any]:
    """The ``--settings`` a claude-native terminal starts the CLI with, without upstream's env."""
    bridge.augment_claude_args((), bridge_dir=root / "bridge")
    path = root / "bridge" / bridge._INVOCATION_SETTINGS_FILE
    settings = json.loads(path.read_text(encoding="utf-8"))
    pinned = settings.pop("env", {})
    if own := {name: pinned[name] for name in pinned.keys() - set(bridge._CLAUDE_HOOK_ENV_PINS)}:
        settings["env"] = own
    return settings


async def test_nothing_configured_changes_no_launch(tmp_path: Path) -> None:
    request = LaunchRequest(LaunchStage.WORKER_SPAWN, "claude-sdk", "claude-sdk", None, {})
    assert claude_usage.launch_contribution(request) is None
    assert "env" not in await _sdk_settings()
    assert "env" not in _native_settings(tmp_path)


def _runner_env(host_env: dict[str, str], binding_token: str = "") -> dict[str, str]:
    return connect._build_runner_env(
        host_env,
        server_url="",
        runner_id="",
        binding_token=binding_token,
        workspace="",
        parent_pid=0,
    )


def test_the_host_forwards_its_window_to_its_runners() -> None:
    env = _runner_env({WINDOW_SETTING: "300000", CLAUDE_WINDOW_ENV: "200000"})
    assert env[WINDOW_SETTING] == "300000"
    assert CLAUDE_WINDOW_ENV not in env


def _run_as_a_runner_of(
    monkeypatch: pytest.MonkeyPatch, host_env: dict[str, str], **enforced: object
) -> None:
    """Make this process a runner that a server with *enforced* values launched on a host."""
    rows = {
        name: SimpleNamespace(mode=registry.ENFORCED, value=value)
        for name, value in enforced.items()
    }
    state.build_central_settings(
        config={},
        environ={},
        store=SimpleNamespace(cached=lambda: rows),  # type: ignore[arg-type]
        feature_enabled=lambda feature: False,
    )
    payload = {"kind": "host.launch_runner", "binding_token": "tok-1"}
    server_runner_settings.add_to_launch_payload(payload)
    state.configure_server(None)
    server_runner_settings.remember("tok-1", json.loads(json.dumps(payload)))
    known = _runner_env({}).items()
    for name, value in _runner_env(host_env, "tok-1").items() - known:
        monkeypatch.setenv(name, value)


async def test_the_enforced_values_reach_both_harnesses_and_beat_the_host_s(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = {WINDOW_SETTING: "300000", LABEL_SETTING: "host-label"}
    _run_as_a_runner_of(
        monkeypatch, host, claude_auto_compact_window=250000, claude_client_label="team-label"
    )
    # The worker reads the enforced window from the environment its runner gives it.
    worker = _sdk_worker_env()
    for name in (registry.setting_named(CENTRAL_WINDOW).env_var, WINDOW_SETTING):
        monkeypatch.setenv(name, worker[name])

    assert (await _sdk_settings())["env"] == {CLAUDE_WINDOW_ENV: "250000"}
    assert _native_settings(tmp_path)["env"] == {CLAUDE_WINDOW_ENV: "250000"}
    assert CLAUDE_WINDOW_ENV not in worker
    assert _sent_label(worker, monkeypatch) == "team-label"


def test_an_enforced_label_alone_gets_the_window_and_the_guards(
    claude_login: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _run_as_a_runner_of(monkeypatch, {}, claude_client_label="team-label")
    env = _sdk_worker_env()
    assert (env[LABEL_SETTING], env[CLAUDE_WINDOW_ENV]) == ("team-label", "400000")

    claude_login.unlink()
    assert not _sdk_worker_env().get(LABEL_SETTING)
    assert "no Claude subscription login" in _messages(caplog)[0]


def test_a_label_in_claude_settings_beats_the_enforced_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_claude_settings(tmp_path, "user", {"env": {CLAUDE_LABEL_ENV: "my-label"}})
    _run_as_a_runner_of(monkeypatch, {}, claude_client_label="team-label")
    assert _sdk_worker_env()[LABEL_SETTING] == "my-label"


async def test_nothing_enforced_leaves_both_harnesses_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = _sdk_worker_env()
    _run_as_a_runner_of(monkeypatch, {})
    assert _sdk_worker_env() == before
    assert "env" not in await _sdk_settings()
    assert "env" not in _native_settings(tmp_path)


async def test_the_host_window_beats_an_inherited_one_on_both_harnesses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(WINDOW_SETTING, " 300000 ")
    monkeypatch.setenv(CLAUDE_WINDOW_ENV, "200000")
    # The command line's settings outrank this file and the environment in Claude Code.
    _write_claude_settings(tmp_path, "user", {"env": {CLAUDE_WINDOW_ENV: "150000"}})

    assert (await _sdk_settings())["env"] == {CLAUDE_WINDOW_ENV: "300000"}
    native = _native_settings(tmp_path)
    assert native["env"] == {CLAUDE_WINDOW_ENV: "300000"}
    assert native["autoCompactEnabled"] is True


@pytest.mark.parametrize("executor", ["claude-native", "claude-sdk"])
def test_the_window_joins_the_env_a_launch_already_sets_and_is_added_once(
    executor: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(WINDOW_SETTING, "300000")
    given: Any = {"env": {"A": "1"}, "model": "opus"}
    if executor == "claude-sdk":
        given = json.dumps(given)

    applied = mcp_disabled_servers.apply_claude_settings(
        given, executor=executor, active_harnesses=None
    )

    settings = json.loads(applied) if isinstance(applied, str) else applied
    assert settings == {"env": {"A": "1", CLAUDE_WINDOW_ENV: "300000"}, "model": "opus"}
    again = mcp_disabled_servers.apply_claude_settings(
        applied, executor=executor, active_harnesses=None
    )
    assert again is applied


@pytest.mark.parametrize("value", ["99999", "1000001", "-1", "200k", "4e5", "auto"])
async def test_an_invalid_window_is_reported_once_and_not_applied(
    value: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setenv(WINDOW_SETTING, value)
    with caplog.at_level(logging.WARNING, logger=claude_usage.__name__):
        _sdk_worker_env()
        (message,) = _messages(caplog)
        assert "env" not in await _sdk_settings()
        assert "env" not in _native_settings(tmp_path)
    assert _messages(caplog) == [message]
    assert message.startswith(f"Ignoring {WINDOW_SETTING}: it must be ")
    assert value in message


def _messages(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == claude_usage.__name__]


def _sent_label(worker_env: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> str | None:
    """The label the executor in a worker started with *worker_env* gives the CLI."""
    monkeypatch.setenv(LABEL_SETTING, worker_env[LABEL_SETTING])
    return ClaudeSDKExecutor()._extra_env.get(CLAUDE_LABEL_ENV)


def test_a_label_on_a_subscription_login_is_kept_with_a_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(LABEL_SETTING, LABEL)
    env = _sdk_worker_env()
    assert env[CLAUDE_WINDOW_ENV] == "400000"
    assert _sent_label(env, monkeypatch) == LABEL


@pytest.mark.parametrize("name", [WINDOW_SETTING, CLAUDE_WINDOW_ENV])
def test_a_kept_label_leaves_a_window_from_the_environment_alone(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(LABEL_SETTING, LABEL)
    monkeypatch.setenv(name, "300000")
    env = _sdk_worker_env()
    assert env[LABEL_SETTING] == LABEL
    assert env.get(CLAUDE_WINDOW_ENV) == ("300000" if name == CLAUDE_WINDOW_ENV else None)


def _model_window(window: object, **settings: object) -> dict[str, object]:
    return {"modelSettings": {"claude-opus-5-6": {"autoCompactWindow": window}}, **settings}


@pytest.mark.parametrize("source", ["user", "managed"])
@pytest.mark.parametrize(
    ("settings", "pinned"),
    [
        ({"env": {CLAUDE_WINDOW_ENV: "200000"}}, False),
        ({"autoCompactWindow": 200000}, False),
        (_model_window(200000), False),
        (_model_window("auto"), True),
        (_model_window("auto", autoCompactWindow=200000), True),
        ({"modelSettings": {"claude-haiku-5-5": {"autoCompactWindow": 200000}}}, True),
    ],
    ids=["env", "every-model", "this-model", "auto", "auto-over-every-model", "other-model"],
)
def test_a_kept_label_leaves_a_window_from_claude_settings_alone(
    settings: dict[str, Any],
    pinned: bool,
    source: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write_claude_settings(tmp_path, source, settings)
    monkeypatch.setenv(LABEL_SETTING, LABEL)
    env = _sdk_worker_env(HARNESS_CLAUDE_SDK_MODEL="claude-opus-5-6[1m]")
    assert env[LABEL_SETTING] == LABEL
    assert env.get(CLAUDE_WINDOW_ENV) == ("400000" if pinned else None)


@pytest.mark.parametrize("source", ["user", "managed"])
def test_a_label_in_claude_settings_beats_the_host_s(
    source: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_claude_settings(tmp_path, source, {"env": {CLAUDE_LABEL_ENV: "my-label"}})
    monkeypatch.setenv(LABEL_SETTING, LABEL)
    assert _sent_label(_sdk_worker_env(), monkeypatch) == "my-label"


def test_a_managed_label_beats_the_user_s(tmp_path: Path) -> None:
    _write_claude_settings(tmp_path, "user", {"env": {CLAUDE_LABEL_ENV: "my-label"}})
    _write_claude_settings(tmp_path, "managed", {"env": {CLAUDE_LABEL_ENV: "org-label"}})
    assert _sdk_worker_env()[LABEL_SETTING] == "org-label"


def test_an_inherited_label_is_never_used(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(CLAUDE_LABEL_ENV, "inherited")
    assert not _sdk_worker_env().get(LABEL_SETTING)
    assert CLAUDE_LABEL_ENV not in ClaudeSDKExecutor()._extra_env


async def test_a_refused_label_in_claude_settings_does_not_reach_a_turn_that_copies_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    own = {CLAUDE_LABEL_ENV: "cli", "ANTHROPIC_BEDROCK_BASE_URL": "https://gateway.example.com"}
    _write_claude_settings(tmp_path, "user", {"env": own})
    monkeypatch.setenv(LABEL_SETTING, LABEL)
    monkeypatch.setenv(LABEL_SETTING, _sdk_worker_env()[LABEL_SETTING])

    # Without setting sources the executor hands the CLI the user's settings ``env`` itself.
    options = await _turn_options(ClaudeSDKExecutor(skills_filter="none"))

    assert options.env["ANTHROPIC_BEDROCK_BASE_URL"] == "https://gateway.example.com"
    assert CLAUDE_LABEL_ENV not in options.env
    assert "own clients" in _messages(caplog)[0]


def test_other_harnesses_get_no_label_and_no_window(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(LABEL_SETTING, "cli")
    request = LaunchRequest(LaunchStage.WORKER_SPAWN, "codex", "codex", None, {})
    assert claude_usage.launch_contribution(request) is None


def test_a_setup_token_counts_as_a_subscription_login(
    claude_login: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    claude_login.unlink()
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "fixture")
    monkeypatch.setenv(LABEL_SETTING, LABEL)
    assert _sdk_worker_env()[LABEL_SETTING] == LABEL


def test_the_label_does_not_touch_native_sessions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = claude_main.build_native_claude_terminal_env(None)
    monkeypatch.setenv(LABEL_SETTING, LABEL)
    assert claude_main.build_native_claude_terminal_env(None) == before
    assert "env" not in _native_settings(tmp_path)


def _assert_dropped(
    env: dict[str, str],
    reason: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    assert CLAUDE_WINDOW_ENV not in env
    assert _sent_label(env, monkeypatch) is None
    (message,) = _messages(caplog)
    assert reason in message
    assert "secret" not in message


@pytest.mark.parametrize(
    ("built", "reason"),
    [
        ({"HARNESS_CLAUDE_SDK_API_KEY_HELPER": "printf %s secret"}, "an API key"),
        ({"HARNESS_CLAUDE_SDK_GATEWAY": "true"}, "a gateway"),
        ({"ANTHROPIC_AUTH_TOKEN": "secret"}, "ANTHROPIC_AUTH_TOKEN"),
    ],
    ids=["api-key", "gateway", "auth-token"],
)
def test_the_label_is_dropped_for_the_launch_s_own_credentials(
    built: dict[str, str],
    reason: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setenv(LABEL_SETTING, LABEL)
    _sdk_worker_env(**built)  # a later turn composes again and logs nothing new
    _assert_dropped(_sdk_worker_env(**built), reason, monkeypatch, caplog)


@pytest.mark.parametrize("source", ["user", "managed"])
@pytest.mark.parametrize(
    ("settings", "reason"),
    [
        ({"apiKeyHelper": "print-secret"}, "apiKeyHelper"),
        ({"env": {"ANTHROPIC_API_KEY": "secret"}}, "an API credential"),
        ({"env": {"ANTHROPIC_AUTH_TOKEN": "secret"}}, "an API credential"),
        ({"env": {"CLAUDE_CODE_USE_GATEWAY": "1"}}, "a gateway sign-in"),
        ({"env": {"CLAUDE_CODE_USE_BEDROCK": "1"}}, "a cloud provider"),
    ],
    ids=["key-helper", "api-key", "auth-token", "gateway-sign-in", "cloud"],
)
def test_the_label_is_dropped_for_credentials_in_claude_settings(
    settings: dict[str, Any],
    reason: str,
    source: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _write_claude_settings(tmp_path, source, settings)
    monkeypatch.setenv(LABEL_SETTING, LABEL)
    _assert_dropped(_sdk_worker_env(), reason, monkeypatch, caplog)


def _write_project_settings(directory: Path, name: str, settings: dict[str, Any]) -> None:
    path = directory / ".claude" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(settings), encoding="utf-8")


@pytest.mark.parametrize("name", ["settings.json", "settings.local.json"])
@pytest.mark.parametrize(
    ("settings", "reason"),
    [
        ({"apiKeyHelper": "print-secret"}, "apiKeyHelper"),
        ({"env": {"ANTHROPIC_API_KEY": "secret"}}, "an API credential"),
        ({"env": {"ANTHROPIC_AUTH_TOKEN": "secret"}}, "an API credential"),
    ],
    ids=["key-helper", "api-key", "auth-token"],
)
def test_the_label_is_dropped_for_credentials_in_project_settings(
    settings: dict[str, Any],
    reason: str,
    name: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _write_project_settings(tmp_path / "project", name, settings)
    monkeypatch.setenv(LABEL_SETTING, LABEL)
    _assert_dropped(_sdk_worker_env(), reason, monkeypatch, caplog)


@pytest.mark.parametrize(
    ("built", "spec_cwd", "settings_at"),
    [
        ({"HARNESS_CLAUDE_SDK_CWD": "other"}, None, "other"),
        ({}, "nested", "project/nested"),
        ({"HARNESS_CLAUDE_SDK_CWD": "repository/below"}, None, "repository"),
    ],
    ids=["session-folder", "agent-folder", "git-root"],
)
def test_project_settings_are_those_of_the_folder_claude_works_in(
    built: dict[str, str], spec_cwd: str | None, settings_at: str, tmp_path: Path
) -> None:
    (tmp_path / "repository" / ".git").mkdir(parents=True)
    _write_project_settings(tmp_path / settings_at, "settings.json", {"apiKeyHelper": "print"})
    env = {name: str(tmp_path / value) for name, value in built.items()}
    spec = SimpleNamespace(os_env=SimpleNamespace(cwd=spec_cwd)) if spec_cwd else None
    request = LaunchRequest(
        LaunchStage.WORKER_SPAWN,
        "claude-sdk",
        "claude-sdk",
        "s1",
        {**env, LABEL_SETTING: LABEL},
        spec=spec,
    )
    contribution = claude_usage.launch_contribution(request)
    assert contribution is not None
    assert contribution.env == {LABEL_SETTING: ""}


def test_a_project_s_window_is_left_alone_and_its_label_is_not_used(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = {"autoCompactWindow": 200000, "env": {CLAUDE_LABEL_ENV: "their-label"}}
    _write_project_settings(tmp_path / "project", "settings.json", project)
    assert not _sdk_worker_env().get(LABEL_SETTING)
    monkeypatch.setenv(LABEL_SETTING, LABEL)
    env = _sdk_worker_env()
    assert env[LABEL_SETTING] == LABEL
    assert CLAUDE_WINDOW_ENV not in env


@pytest.mark.parametrize("source", ["environment", "settings"])
def test_the_label_is_kept_when_a_gateway_address_carries_the_login(
    source: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    address = {"ANTHROPIC_BASE_URL": "https://gateway.example.com"}
    if source == "settings":
        _write_claude_settings(tmp_path, "user", {"env": address})
    else:
        monkeypatch.setenv("ANTHROPIC_BASE_URL", address["ANTHROPIC_BASE_URL"])
    monkeypatch.setenv(LABEL_SETTING, LABEL)
    assert _sdk_worker_env()[CLAUDE_WINDOW_ENV] == "400000"


def test_the_label_is_dropped_without_a_subscription_login(
    claude_login: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    claude_login.unlink()
    monkeypatch.setenv("ANTHROPIC_API_KEY", "secret")
    monkeypatch.setenv(LABEL_SETTING, LABEL)
    _assert_dropped(_sdk_worker_env(), "no Claude subscription login", monkeypatch, caplog)


@pytest.mark.parametrize(
    ("auth_mode", "agent_provider", "refusal"),
    [
        ("virtual_key", None, "a managed connection\x27s key"),
        ("subscription_passthrough", None, None),
        # Model access the agent names replaces a connection the project does not enforce.
        ("virtual_key", "own-login", None),
        ("virtual_key", "team", "a gateway\x27s own credential"),
        ("subscription_passthrough", "team", "a gateway\x27s own credential"),
    ],
)
def test_the_label_follows_the_login_a_session_of_a_managed_connection_runs_on(
    auth_mode: str,
    agent_provider: str | None,
    refusal: str | None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    team = {"base_url": "https://team.example.com/v1", "api_key": "secret"}
    providers = {
        "own-login": {"kind": "subscription", "cli": "claude"},
        "team": {"kind": "gateway", "anthropic": {**team, "models": {"default": "team-claude"}}},
    }
    config_home = isolate_provider_resolution(monkeypatch, tmp_path / "config")
    (config_home / "config.yaml").write_text(json.dumps({"providers": providers}))
    monkeypatch.setenv(LABEL_SETTING, LABEL)
    connection = DeliveredConnection(
        "c1", "https://gateway.example.com/v1", "secret", (), auth_mode=auth_mode, enforced=False
    )
    executor = ExecutorSpec(
        type="omnigent",
        config={"harness": "claude-sdk"},
        auth=ProviderAuth(agent_provider) if agent_provider else None,
    )
    spec = AgentSpec(spec_version=1, name="agent", instructions="Help.", executor=executor)
    route_session("s1", "claude", "c1", connection)
    try:
        built = runner_app._build_spawn_env_from_spec(spec, "claude-sdk", session_id="s1")
    finally:
        forget_sessions()
    env = _build_harness_spawn_env(built)
    if refusal is None:
        assert env[CLAUDE_WINDOW_ENV] == "400000"
        assert _sent_label(env, monkeypatch) == LABEL
    else:
        _assert_dropped(env, refusal, monkeypatch, caplog)


@pytest.mark.parametrize("label", ["cli", "claude-vscode", "claude-desktop", " CLI ", "sdk-py"])
def test_a_label_of_anthropic_s_own_clients_is_refused(
    label: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv(LABEL_SETTING, label)
    _assert_dropped(_sdk_worker_env(), "Anthropic's own clients", monkeypatch, caplog)


@pytest.mark.parametrize("pinned", [True, False], ids=["server config", "Admin page"])
def test_a_refused_central_label_keeps_the_server_running_and_is_explained(
    pinned: bool, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A name that an earlier version accepted."""
    from omnigent._fork.central_settings.routes import setting_payload

    state._warn_refused_once.cache_clear()
    row = SimpleNamespace(mode=registry.ENFORCED, value="claude-example")
    rows = {} if pinned else {CENTRAL_LABEL: row}
    store = SimpleNamespace(cached=lambda: rows, read_all=lambda: rows)
    central = state.build_central_settings(
        config={"central_settings": {CENTRAL_LABEL: "claude-example"}} if pinned else {},
        environ={},
        store=store,  # type: ignore[arg-type]
        feature_enabled=lambda feature: False,
    )
    central.enforced_value(CENTRAL_LABEL)
    central.enforced_value(CENTRAL_LABEL)
    setting = registry.setting_named(CENTRAL_LABEL)
    assert setting is not None
    hosts = SimpleNamespace(online_host_ids=list)
    shown = setting_payload(setting, central.current(setting), hosts)
    assert (shown["mode"], shown["value"]) == (registry.ENFORCED, "claude-example")
    assert "'claude-example' is refused, because names like it belong to" in shown["refusal"]
    assert caplog.text.count(shown["refusal"]) == 1

    state.configure_server(None)
    claude_usage._warn_once.cache_clear()
    _run_as_a_runner_of(monkeypatch, {}, claude_client_label="claude-example")
    assert LABEL_SETTING not in _sdk_worker_env()
    assert "Ignoring the central setting claude_client_label" in caplog.text


def test_a_refused_label_cannot_be_saved_but_can_be_left_behind() -> None:
    writes: list[str] = []
    rows = {CENTRAL_LABEL: SimpleNamespace(mode=registry.ENFORCED, value="claude-example")}

    def write(_name: str, *, mode: str, **_options: object) -> None:
        writes.append(mode)

    central = state.CentralSettings(
        store=SimpleNamespace(read_all=lambda: rows, write=write),  # type: ignore[arg-type]
        feature_enabled=lambda feature: False,
        pins={},
    )
    options = {"value": "claude-example", "actor": None, "require_admin": False}
    with pytest.raises(state.InvalidSettingError, match="'claude-example' is refused"):
        central.set_value(CENTRAL_LABEL, mode=registry.ENFORCED, **options)
    central.set_value(CENTRAL_LABEL, mode=registry.HOST_DECIDES, **options)
    assert writes == [registry.HOST_DECIDES]


def test_a_window_is_the_enforced_one_then_the_host_s() -> None:
    assert claude_usage.chosen_window(250000, "300000") == "250000"
    assert claude_usage.chosen_window(None, "300000") == "300000"
    assert claude_usage.chosen_window(None, None) is None


def test_a_label_comes_from_claude_then_the_enforced_value_then_the_host() -> None:
    assert claude_usage.chosen_label("own", "central", "host") == "own"
    assert claude_usage.chosen_label(None, "central", "host") == "central"
    assert claude_usage.chosen_label(None, None, "host") == "host"
    assert claude_usage.chosen_label(None, None, "") is None
    # A refused label is not replaced by the next one.
    assert claude_usage.chosen_label("cli", "central", "host") is None
