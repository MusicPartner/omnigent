"""Launch contributions: registry, fold, and the composed runner stages."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from omnigent._fork import copilot_modes, copilot_routes, outbound_privacy
from omnigent._fork.copilot_modes import EXECUTION_ENV
from omnigent._fork.unattended import EXECUTION, LABEL, MODE
from omnigent.errors import OmnigentError
from omnigent.inner import acp_copilot_policy_hook as hook
from omnigent.inner import copilot_executor, copilot_provider, windows_powershell
from omnigent.inner.acp_executor import AcpAgentConfig, AcpExecutor
from omnigent.inner.codex_executor import _CodexAppServerSession
from omnigent.inner.copilot_executor import COPILOT_HOST_ENV_VAR, CopilotExecutor
from omnigent.onboarding import copilot_auth
from omnigent.project_connections import (
    MANAGED_CONNECTION_LABEL_KEY,
    PROJECT_CONNECTION_LABEL_KEY,
    ProjectConnectionError,
)
from omnigent.runner.managed_connection_delivery import NETWORK_REDIRECT_ENV, DeliveredConnection
from omnigent.runtime import launch_contributions as lc
from omnigent.runtime.harnesses.process_manager import _build_harness_spawn_env
from omnigent.runtime.launch_contributions import (
    LaunchContribution,
    LaunchContributor,
    LaunchRequest,
    LaunchStage,
    NativeLaunchPlan,
    apply_contribution,
    compose_env,
    compose_native,
    env_replacement,
    launch_contributors,
    register_launch_contributor,
    worker_start_env,
    wrap_build_spawn_env,
)
from omnigent.server.feature_flags import FEATURES_ENV_VAR
from tests._helpers.managed_route import (
    forget_sessions,
    harness_env,
    route_session,
    routed_labels,
)
from tests._helpers.providers import isolate_provider_resolution
from tests.inner.test_codex_executor import _FakeProcess, _ScriptedStdoutPipe
from tests.inner.test_copilot_executor import _install_fake_copilot, _user
from tests.test_outbound_privacy_fork import _set_flag

CID = "0123456789abcdef0123456789abcdef"
SPAWN = frozenset({LaunchStage.WORKER_SPAWN})
# Keys upstream's builders and the harness spawn already set; no contributor touches them.
UPSTREAM_KEYS = {
    "OTEL_EXPORTER_OTLP_ENDPOINT": "http://collector.example.com:4318",
    "TRACEPARENT": "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01",
    "OMNIGENT_HARNESS_STDERR_ENABLED": "1",
    "RUST_LOG": "debug",
    "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
    "HARNESS_COPILOT_PROVIDER_BASE_URL": "https://provider.example.com/v1",
    "HARNESS_COPILOT_PROVIDER_TYPE": "openai",
    "HARNESS_COPILOT_PROVIDER_AUTH_COMMAND": "token-helper",
    "HARNESS_COPILOT_PROVIDER_WIRE_API": "completions",
}
BUILT = {**UPSTREAM_KEYS, "PATH": "/bin", "HTTPS_PROXY": "http://repository.example.com"}
# A Copilot worker the server did not enrol: blank, so the host's own value cannot enrol it.
NOT_ENROLLED = {**BUILT, EXECUTION_ENV: "", "HARNESS_COPILOT_PERMISSION_MODE": ""}
DELIVERED = DeliveredConnection(
    CID,
    "https://gateway.example.com/v1",
    "sk-fixture-1234567890",
    (
        {"id": "gateway-model", "default": True, "families": ["claude", "codex"]},
        {"id": "claude-haiku", "families": ["claude"]},
    ),
    "https://gateway.example.com/anthropic",
)


@pytest.fixture
def empty_registry(monkeypatch: pytest.MonkeyPatch) -> list[LaunchContributor]:
    registered: list[LaunchContributor] = []
    monkeypatch.setattr(lc, "_registered", registered)
    monkeypatch.setattr(lc, "_frozen", None)
    return registered


def _request(env: dict[str, str] | None, stage: LaunchStage = LaunchStage.WORKER_SPAWN):
    return LaunchRequest(stage, "copilot", "copilot", "s1", env)


def _contributor(
    id: str,
    order: int,
    contribution: LaunchContribution | None,
    stage: LaunchStage = LaunchStage.WORKER_SPAWN,
) -> LaunchContributor:
    return LaunchContributor(id, order, frozenset({stage}), lambda request: contribution)


@pytest.mark.usefixtures("empty_registry")
def test_registration_rejects_a_duplicate_id_an_equal_order_and_a_late_contributor() -> None:
    register_launch_contributor(_contributor("a", 1, None))
    with pytest.raises(ValueError, match="already registered"):
        register_launch_contributor(_contributor("a", 2, None))
    with pytest.raises(ValueError, match="share order 1"):
        register_launch_contributor(_contributor("b", 1, None))
    launch_contributors()
    with pytest.raises(RuntimeError, match="already frozen"):
        register_launch_contributor(_contributor("c", 3, None))


def test_the_fork_registers_its_contributors_in_today_s_nesting_order() -> None:
    spawn, start = LaunchStage.WORKER_SPAWN, LaunchStage.WORKER_START
    process, native = LaunchStage.AGENT_PROCESS, LaunchStage.NATIVE_LAUNCH
    assert [(item.id, item.order, item.stages) for item in launch_contributors()] == [
        ("copilot-permission-mode", 100, {spawn}),
        ("managed-connection", 200, {spawn, LaunchStage.NATIVE_SESSION}),
        ("copilot-cli-route", 250, {process}),
        ("privacy", 300, {spawn, process, native}),
        ("claude-usage", 350, {spawn}),
        ("copilot-cli-modes", 390, {process}),
        ("copilot-cli-policy-hook", 400, {process}),
        ("review", 500, {start}),
        ("windows", 600, {process, native}),
    ]


@pytest.mark.usefixtures("empty_registry")
def test_contributions_fold_in_order_over_a_copy_and_unset_before_set() -> None:
    seen: list[dict[str, str]] = []

    def second(request: LaunchRequest) -> LaunchContribution:
        seen.append(dict(request.env or {}))
        return LaunchContribution(env={"B": "2"}, env_unset=frozenset({"A", "GONE"}))

    register_launch_contributor(_contributor("late", 20, LaunchContribution(env={"A": "9"})))
    register_launch_contributor(
        LaunchContributor("early", 10, SPAWN, lambda request: LaunchContribution(env={"A": "1"}))
    )
    register_launch_contributor(LaunchContributor("middle", 15, SPAWN, second))
    built = {"GONE": "x", "KEEP": "y"}
    assert compose_env(_request(built)) == {"KEEP": "y", "B": "2", "A": "9"}
    assert seen == [{"GONE": "x", "KEEP": "y", "A": "1"}]
    assert built == {"GONE": "x", "KEEP": "y"}


@pytest.mark.usefixtures("empty_registry")
def test_a_stage_runs_only_its_contributors_and_an_absent_env_stays_absent() -> None:
    register_launch_contributor(
        _contributor("start", 1, LaunchContribution(env={"S": "1"}), LaunchStage.WORKER_START)
    )
    assert compose_env(_request({"E": "1"})) == {"E": "1"}
    assert compose_env(_request(None)) is None
    assert compose_env(_request(None, LaunchStage.WORKER_START)) == {"S": "1"}


@pytest.mark.usefixtures("empty_registry")
def test_a_contributor_refusal_propagates_unchanged() -> None:
    refusal = ProjectConnectionError("declined")

    def refuse(request: LaunchRequest) -> LaunchContribution:
        raise refusal

    register_launch_contributor(LaunchContributor("refuse", 1, SPAWN, refuse))
    with pytest.raises(ProjectConnectionError) as raised:
        compose_env(_request({}))
    assert raised.value is refusal


def _spec(permission_mode: str | None = None) -> SimpleNamespace:
    config = {"permission_mode": permission_mode} if permission_mode else {}
    return SimpleNamespace(executor=SimpleNamespace(config=config))


def _spawn(harness: str, *, session_id: str = "s1", permission_mode: str | None = None):
    build = wrap_build_spawn_env(lambda spec, harness, **kwargs: dict(BUILT))
    return build(_spec(permission_mode), harness, session_id=session_id)


@pytest.fixture
def host_without_proxy(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    isolate_provider_resolution(monkeypatch, tmp_path / "config")
    for name in NETWORK_REDIRECT_ENV:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("SSL_CERT_FILE", "/etc/ssl/operator.pem")
    yield
    forget_sessions()


@pytest.mark.parametrize("harness", ["claude-sdk", "codex", "copilot", "acp:copilot-cli"])
@pytest.mark.usefixtures("host_without_proxy")
def test_an_unrouted_session_changes_nothing_but_its_own_features_keys(
    harness: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_flag(monkeypatch, enabled=False)
    assert _spawn(harness, permission_mode="auto") == {
        **BUILT,
        **({"HARNESS_COPILOT_PERMISSION_MODE": "auto"} if harness == "copilot" else {}),
    }


@pytest.mark.parametrize("windows", [False, True], ids=["posix", "windows"])
@pytest.mark.parametrize("harness", ["claude-sdk", "codex", "copilot", "acp:copilot-cli"])
@pytest.mark.usefixtures("host_without_proxy")
def test_privacy_adds_only_claude_code_switches_and_flips_live(
    harness: str, windows: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(outbound_privacy, "_is_windows", lambda: windows)
    monkeypatch.delenv("CLAUDE_CODE_USE_POWERSHELL_TOOL", raising=False)
    claude_on = {
        **BUILT,
        **outbound_privacy.CLAUDE_CODE_PRIVACY_ENV,
        **({"CLAUDE_CODE_USE_POWERSHELL_TOOL": "1"} if windows else {}),
    }
    for enabled in (True, False, True):
        _set_flag(monkeypatch, enabled=enabled)
        assert _spawn(harness) == (claude_on if enabled and harness == "claude-sdk" else BUILT)


@pytest.mark.parametrize(
    ("family", "harness"),
    [("copilot", "copilot"), ("copilot", "acp:copilot-cli"), ("claude", "claude-sdk")],
)
@pytest.mark.usefixtures("host_without_proxy")
def test_a_routed_session_gets_its_handoff_and_only_the_host_operator_proxy(
    family: str, harness: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_flag(monkeypatch, enabled=True)
    monkeypatch.setattr(outbound_privacy, "_is_windows", lambda: False)
    route_session("s1", family, CID, DELIVERED)
    canonical = "acp" if harness.startswith("acp:") else harness
    handoff = harness_env("s1", canonical, BUILT)
    expected = {
        key: value
        for key, value in BUILT.items()
        if key not in NETWORK_REDIRECT_ENV and key not in handoff
    }
    expected |= {"SSL_CERT_FILE": "/etc/ssl/operator.pem"} | handoff
    if harness == "claude-sdk":
        expected |= outbound_privacy.CLAUDE_CODE_PRIVACY_ENV
    assert _spawn(harness) == expected
    assert _spawn(harness, session_id="other") == (
        {**BUILT, **outbound_privacy.CLAUDE_CODE_PRIVACY_ENV} if harness == "claude-sdk" else BUILT
    )


@pytest.mark.usefixtures("host_without_proxy")
def test_a_routed_session_without_a_key_refuses_the_spawn_but_not_the_worker_start() -> None:
    route_session(
        "s1",
        "copilot",
        CID,
        None,
        refusal="The project's managed connection cannot be used: declined",
    )
    with pytest.raises(OmnigentError, match="declined"):
        _spawn("copilot")
    assert worker_start_env("s1", "copilot", BUILT, {}) == NOT_ENROLLED


@pytest.mark.usefixtures("host_without_proxy")
def test_a_routed_session_whose_route_was_never_prepared_refuses_the_spawn() -> None:
    lc.note_session_labels("s1", routed_labels("copilot", CID))
    with pytest.raises(ProjectConnectionError, match="was not fetched for this session"):
        _spawn("copilot")
    assert worker_start_env("s1", "copilot", BUILT, {}) == NOT_ENROLLED


@pytest.mark.parametrize("harness", ["copilot", "acp"])
def test_the_review_label_sets_the_picker_mode_over_the_spawn_env(harness: str) -> None:
    labels = {
        LABEL: "copilot" if harness == "copilot" else "acp:copilot-cli",
        MODE: "assisted",
        EXECUTION: "plan",
    }
    mode_key = f"HARNESS_{harness.upper()}_PERMISSION_MODE"
    built = {**BUILT, mode_key: "auto"}
    assert worker_start_env("s1", harness, built, labels) == {
        **built,
        mode_key: "assisted",
        EXECUTION_ENV: "plan",
    }
    assert worker_start_env("s1", harness, built, {}) == {**built, EXECUTION_ENV: ""}
    assert worker_start_env("s1", "claude-sdk", built, labels) == built
    assert worker_start_env("s1", harness, None, labels) == {
        mode_key: "assisted",
        EXECUTION_ENV: "plan",
    }
    assert worker_start_env("s1", "claude-sdk", None, labels) is None


def test_a_routed_label_set_alone_changes_no_worker_start_env() -> None:
    labels = {PROJECT_CONNECTION_LABEL_KEY: "copilot", MANAGED_CONNECTION_LABEL_KEY: CID}
    assert worker_start_env("s1", "copilot", BUILT, labels) == NOT_ENROLLED


@pytest.mark.parametrize("harness", ["copilot", "acp"])
@pytest.mark.parametrize("labels", [None, {}, {LABEL: "claude-sdk", MODE: "assisted"}])
def test_the_hosts_environment_cannot_enrol_a_session_in_the_modes(
    harness: str, labels: dict[str, str] | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(EXECUTION_ENV, "autopilot")
    worker = _build_harness_spawn_env(worker_start_env("s1", harness, None, labels))
    monkeypatch.setenv(EXECUTION_ENV, worker[EXECUTION_ENV])
    assert not copilot_modes.enrolled()
    assert copilot_modes.applicable_permission("allow-all") is None


@pytest.mark.parametrize("own", [None, "assisted", "bypassPermissions"])
@pytest.mark.parametrize("harness", ["copilot", "acp"])
def test_only_the_agent_not_the_hosts_environment_sets_the_permission_mode(
    harness: str, own: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnigent.inner import acp_harness
    from omnigent.inner.copilot_executor import CopilotExecutor

    mode_key = f"HARNESS_{harness.upper()}_PERMISSION_MODE"
    monkeypatch.setenv("HARNESS_ACP_COMMAND", "agent --acp")

    def mode_read() -> str:
        if harness == "copilot":
            return CopilotExecutor()._sdk.permission_mode
        return acp_harness._build_acp_executor()._config.permission_mode

    monkeypatch.delenv(mode_key, raising=False)
    unset = mode_read()
    monkeypatch.setenv(mode_key, "bypassPermissions")
    built = {**BUILT, mode_key: own} if own else BUILT
    worker = _build_harness_spawn_env(worker_start_env("s1", harness, built, {}))
    monkeypatch.setenv(mode_key, worker[mode_key])
    assert mode_read() == (own or unset)


# Agent-process and native stages. The expectations below are what the wrappers composed
# before the stages existed; they hold for any composition that keeps behaviour.

PROVIDER_URL = "https://gateway.example.com/v1"
PROVIDER_KEY = "sk-fixture-1234567890"
PROVIDER_MODELS = ({"id": "gateway-model", "default": True},)


def _flags(monkeypatch: pytest.MonkeyPatch, *names: str) -> None:
    monkeypatch.setenv(FEATURES_ENV_VAR, ",".join(names))


def _upstream(function: Any) -> Any:
    """The function the fork wrapped, before any fork wrapper."""
    return function.__fork_original__


def _seed_upstream_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in UPSTREAM_KEYS.items():
        monkeypatch.setenv(name, value)


def _assert_upstream_env_kept(env: dict[str, str], base: dict[str, str]) -> None:
    """Every upstream-set key that reached the launch is still there, unchanged."""
    reached = {name: value for name, value in UPSTREAM_KEYS.items() if base.get(name) == value}
    assert reached
    assert {name: env.get(name) for name in reached} == reached


def _host_shell(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, windows: bool) -> Path | None:
    """Make the host a POSIX one, or a Windows one with a PowerShell 7 install to prefer."""
    monkeypatch.setattr(windows_powershell, "IS_WINDOWS", windows)
    if not windows:
        return None
    pwsh = tmp_path / "pwsh-root" / "PowerShell" / "7" / "pwsh.exe"
    pwsh.parent.mkdir(parents=True)
    pwsh.write_text("", encoding="utf-8")
    monkeypatch.setenv("ProgramW6432", str(tmp_path / "pwsh-root"))
    return pwsh.parent


@pytest.mark.parametrize("hook_on", [False, True], ids=["hook-off", "hook-on"])
@pytest.mark.parametrize("routed", [False, True], ids=["unrouted", "routed"])
@pytest.mark.parametrize("privacy", [False, True], ids=["privacy-off", "privacy-on"])
@pytest.mark.parametrize("command", ["copilot --acp", "goose acp"])
def test_the_acp_agent_env_composes_connection_privacy_and_hook(
    command: str,
    privacy: bool,
    routed: bool,
    hook_on: bool,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("COPILOT_HOME", str(tmp_path))
    _flags(
        monkeypatch,
        *(["outbound_privacy"] if privacy else []),
        *(["acp_policy_all_tools"] if hook_on else []),
    )
    route = copilot_provider.copilot_route(PROVIDER_URL, PROVIDER_KEY, PROVIDER_MODELS)
    handoff = copilot_provider.provider_handoff_env(route)
    if routed:
        for name, value in handoff.items():
            monkeypatch.setenv(name, value)
    executor = AcpExecutor(AcpAgentConfig(command=command))
    executor._policy_evaluator = lambda *_: None  # type: ignore[assignment,return-value]
    copilot = command.startswith("copilot")
    base = _upstream(AcpExecutor._build_spawn_env)(executor)

    env = executor._build_spawn_env()

    expected = {key: value for key, value in base.items() if key not in handoff}
    if copilot:
        expected["COPILOT_HOME"] = str(tmp_path)
    if copilot and routed:
        expected |= copilot_routes.cli_provider_env(route, "gateway-model")
    if copilot and privacy:
        expected["COPILOT_TELEMETRY_DISABLED"] = "true"
    if copilot and hook_on:
        expected[hook.ASK_ALL_ENV] = "1"
    assert env == expected
    hook_file = tmp_path / "hooks" / hook.HOOK_FILE_NAME
    assert getattr(executor, hook._HOOK_PATH_ATTR) == (hook_file if copilot and hook_on else None)
    assert hook_file.exists() is (copilot and hook_on)


def test_a_gated_copilot_spawn_holds_its_lease_before_the_previous_one_is_released(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("COPILOT_HOME", str(tmp_path))
    config = AcpAgentConfig(command="copilot --acp", permission_mode="assisted")
    executor = AcpExecutor(config)
    executor._policy_evaluator = lambda *_: None  # type: ignore[assignment,return-value]
    executor._copilot_gate = SimpleNamespace(environment=lambda: {"OMNIGENT_ACP_GATE_PORT": "1"})
    leases = lambda: sorted(  # noqa: E731
        path.name for path in (tmp_path / "hooks").glob(f"{hook.LEASE_PREFIX}*")
    )
    held_while_writing: list[list[str]] = []
    write_hook_file = hook.prepare_spawn_env

    def spy(*args: Any, **kwargs: Any) -> Any:
        held_while_writing.append(leases())
        return write_hook_file(*args, **kwargs)

    monkeypatch.setattr(hook, "prepare_spawn_env", spy)

    executor._build_spawn_env()
    (first,) = leases()
    executor._build_spawn_env()

    (second,) = leases()
    assert second != first
    assert held_while_writing == [[first], sorted([first, second])]
    assert getattr(executor, hook._HOOK_LEASE_ATTR).name == second


@pytest.mark.parametrize("windows", [False, True], ids=["posix", "windows"])
@pytest.mark.parametrize("privacy", [False, True], ids=["privacy-off", "privacy-on"])
def test_the_claude_native_terminal_env_gets_privacy_then_the_windows_shell(
    privacy: bool,
    windows: bool,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from omnigent.harnesses.claude_native import main as claude_main

    monkeypatch.delenv("CLAUDE_CODE_USE_POWERSHELL_TOOL", raising=False)
    _flags(monkeypatch, *(["outbound_privacy"] if privacy else []))
    monkeypatch.setattr(outbound_privacy, "_is_windows", lambda: windows)
    pwsh_dir = _host_shell(monkeypatch, tmp_path, windows=windows)
    expected = _upstream(claude_main.build_native_claude_terminal_env)(None)
    if privacy:
        expected |= outbound_privacy.claude_privacy_env(expected)
    expected = windows_powershell.prepare_native_powershell_env(
        expected, installation_env=os.environ
    )

    env = claude_main.build_native_claude_terminal_env(None)

    assert env == expected
    assert (env.get("DISABLE_TELEMETRY") == "1") is privacy
    if pwsh_dir is not None:
        assert next(value for key, value in env.items() if key.upper() == "PATH").startswith(
            str(pwsh_dir)
        )


@pytest.mark.parametrize("windows", [False, True], ids=["posix", "windows"])
def test_upstream_launch_keys_survive_the_acp_and_claude_native_stages(
    windows: bool, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("COPILOT_HOME", str(tmp_path))
    _flags(monkeypatch, "outbound_privacy", "acp_policy_all_tools")
    monkeypatch.setattr(outbound_privacy, "_is_windows", lambda: windows)
    _host_shell(monkeypatch, tmp_path, windows=windows)
    executor = AcpExecutor(AcpAgentConfig(command="copilot --acp"))
    executor._policy_evaluator = lambda *_: None  # type: ignore[assignment,return-value]

    acp = lc.wrap_acp_spawn_env(lambda _self: dict(BUILT))(executor)
    claude = lc.wrap_claude_terminal_env(lambda *_: dict(BUILT))(None)

    for env in (acp, claude):
        assert {name: env[name] for name in UPSTREAM_KEYS} == UPSTREAM_KEYS


@pytest.mark.parametrize("windows", [False, True], ids=["posix", "windows"])
@pytest.mark.parametrize("privacy", [False, True], ids=["privacy-off", "privacy-on"])
async def test_the_copilot_sdk_runtime_env_gets_the_windows_shell_and_privacy(
    privacy: bool,
    windows: bool,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    state = _install_fake_copilot(monkeypatch, [[]])
    monkeypatch.setenv("COPILOT_GITHUB_TOKEN", "gho_x")
    monkeypatch.delenv(COPILOT_HOST_ENV_VAR, raising=False)
    monkeypatch.setattr(copilot_executor, "_AMBIENT_HOST", None)
    monkeypatch.setattr(copilot_auth, "copilot_github_host", lambda config=None: None)
    _seed_upstream_env(monkeypatch)
    _flags(monkeypatch, *(["outbound_privacy"] if privacy else []))
    _host_shell(monkeypatch, tmp_path, windows=windows)
    # The worker's own settings, a provider's key command among them, stop at the worker.
    base = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith("HARNESS_COPILOT_")
    }
    expected = windows_powershell.prepare_native_powershell_env(base, installation_env=os.environ)
    expected |= {"COPILOT_TELEMETRY_DISABLED": "true"} if privacy else {}
    executor = CopilotExecutor()

    async for _ in executor.run_turn([_user("hi")], tools=[], system_prompt=""):
        pass

    env = state["client_kwargs"][0]["runtime"]["env"]
    assert env == expected
    _assert_upstream_env_kept(env, base)
    await executor.close()


@pytest.fixture
def agent_requests(
    empty_registry: list[LaunchContributor], monkeypatch: pytest.MonkeyPatch
) -> list[LaunchRequest]:
    """A worker of session ``s1`` whose stages each add an override naming the stage."""
    seen: list[LaunchRequest] = []

    def contribute(request: LaunchRequest) -> LaunchContribution:
        seen.append(request)
        return LaunchContribution(config_overrides=(f'probe="{request.stage}"',))

    register_launch_contributor(LaunchContributor("probe", 1, frozenset(LaunchStage), contribute))
    monkeypatch.setattr("sys.argv", ["_runner", "--harness", "h", "--conversation-id", "s1"])
    return seen


async def test_a_codex_sdk_launch_gets_its_contributions_once_and_none_of_the_native_ones(
    agent_requests: list[LaunchRequest], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    prepared: list[list[str]] = []

    async def prepare(_home: Path, overrides: list[str], **_kwargs: Any) -> list[str]:
        prepared.append(list(overrides))
        return prepared[-1]

    monkeypatch.setattr(
        "omnigent.harnesses.codex_native.app_server.prepare_codex_provider_config",
        lc.wrap_codex_provider_config(prepare),
    )
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex-home"))
    session = _CodexAppServerSession(
        codex_path="codex", cwd=str(tmp_path), env={}, tool_executor=None
    )
    spawned: list[tuple[str, ...]] = []

    async def spawn(*argv: str, **_kwargs: Any) -> _FakeProcess:
        spawned.append(argv)
        process = _FakeProcess()
        process.stdout = _ScriptedStdoutPipe([])
        return process

    monkeypatch.setattr("omnigent.inner.codex_executor._create_subprocess_exec", spawn)
    monkeypatch.setattr(session, "_request", AsyncMock(return_value={"result": {}}))
    try:
        await session.start()
    finally:
        await session.close()

    assert len(prepared) == 1
    (argv,) = spawned
    assert [arg for arg in argv if arg.startswith("probe=")] == ['probe="agent_process"']
    assert [(item.stage, item.session_id) for item in agent_requests] == [
        (LaunchStage.AGENT_PROCESS, "s1")
    ]


@pytest.mark.parametrize("harness", ["copilot", "acp", "claude-sdk"])
def test_an_agent_launch_carries_its_session_and_the_route_its_worker_holds(
    harness: str, agent_requests: list[LaunchRequest], monkeypatch: pytest.MonkeyPatch
) -> None:
    route = copilot_provider.copilot_route(PROVIDER_URL, PROVIDER_KEY, PROVIDER_MODELS)
    held = None if harness == "claude-sdk" else route
    executor = SimpleNamespace(_managed_provider=held)

    lc.agent_process_env(harness, {"KEY": PROVIDER_KEY}, executor)
    monkeypatch.setattr("sys.argv", ["omnigent"])
    lc.agent_process_env(harness, {})

    in_worker, elsewhere = agent_requests
    assert (in_worker.session_id, in_worker.route) == ("s1", held)
    assert (elsewhere.session_id, elsewhere.route) == (None, None)
    assert PROVIDER_KEY not in repr(agent_requests)


@pytest.mark.usefixtures("empty_registry")
def test_a_native_plan_folds_every_field_in_order() -> None:
    native = LaunchStage.NATIVE_LAUNCH
    register_launch_contributor(
        _contributor(
            "first",
            1,
            LaunchContribution(
                env={"A": "1"},
                env_unset=frozenset({"GONE"}),
                config_overrides=("a=1",),
                args=("--first",),
                model="model-1",
            ),
            native,
        )
    )
    register_launch_contributor(
        _contributor(
            "second",
            2,
            LaunchContribution(
                config_overrides=("b=2",),
                args=("--second",),
                model="model-2",
            ),
            native,
        )
    )
    register_launch_contributor(_contributor("last", 3, LaunchContribution(), native))
    built = {"GONE": "x", "KEEP": "y"}

    plan = compose_native(LaunchRequest(native, "codex-native", "codex-native", "s1", built))

    assert plan == NativeLaunchPlan(
        {"KEEP": "y", "A": "1"},
        frozenset({"GONE"}),
        ("--first", "--second"),
        ("a=1", "b=2"),
        "model-2",
    )
    assert built == {"GONE": "x", "KEEP": "y"}


@pytest.mark.parametrize(
    ("before", "after", "unset"),
    [
        ({"A": "1"}, {"A": "1"}, None),
        ({"A": "1", "B": "2"}, {"A": "9", "C": "3"}, frozenset({"B"})),
    ],
    ids=["unchanged", "changed-added-removed"],
)
def test_an_edited_copy_becomes_the_contribution_that_reproduces_it(
    before: dict[str, str], after: dict[str, str], unset: frozenset[str] | None
) -> None:
    contribution = env_replacement(before, after)
    assert (None if contribution is None else contribution.env_unset) == unset
    applied = dict(before)
    if contribution is not None:
        apply_contribution(applied, contribution)
    assert applied == after


@pytest.mark.parametrize(
    ("stage", "harness"),
    [
        (LaunchStage.WORKER_SPAWN, "claude-sdk"),
        (LaunchStage.AGENT_PROCESS, "codex"),
        (LaunchStage.AGENT_PROCESS, "acp"),
        (LaunchStage.NATIVE_LAUNCH, "codex-native"),
    ],
)
def test_the_windows_contributor_leaves_launches_without_a_powershell_shell_alone(
    stage: LaunchStage, harness: str
) -> None:
    request = LaunchRequest(stage, harness, harness, None, {"PATH": "p"})
    assert windows_powershell.launch_contribution(request) is None


@pytest.mark.parametrize("harness", ["copilot", "claude-sdk", "codex"])
def test_the_policy_hook_and_route_contributors_ignore_every_harness_but_acp(
    harness: str,
) -> None:
    request = LaunchRequest(
        LaunchStage.AGENT_PROCESS, harness, harness, None, {}, executor=object()
    )
    assert hook.spawn_contribution(request) is None
    assert copilot_routes.acp_spawn_contribution(request) is None
