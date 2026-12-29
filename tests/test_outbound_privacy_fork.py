"""Outbound privacy blocks out-of-scope traffic and reduces telemetry without gating updates."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from omnigent._fork import outbound_privacy, patches
from omnigent.runtime.launch_contributions import (
    LaunchRequest,
    LaunchStage,
    wrap_build_spawn_env,
    wrap_codex_app_server_argv,
    wrap_codex_provider_config,
    wrap_codex_sdk_spawn,
)

patches.install()

_PRIVACY_ENV_NAMES = set(outbound_privacy.CLAUDE_CODE_PRIVACY_ENV)
_SERVER_VALUE = "OMNIGENT_SERVER_OUTBOUND_PRIVACY"


def _set_flag(monkeypatch: pytest.MonkeyPatch, *, enabled: bool) -> None:
    if enabled:
        monkeypatch.setenv(_SERVER_VALUE, "1")
    else:
        monkeypatch.delenv(_SERVER_VALUE, raising=False)


def _codex_overrides(argv: list[str]) -> list[str]:
    return [argv[index + 1] for index, arg in enumerate(argv[:-1]) if arg == "-c"]


def test_it_is_off_by_default_and_read_on_each_call(monkeypatch: pytest.MonkeyPatch) -> None:
    for enabled in (False, True, False):
        _set_flag(monkeypatch, enabled=enabled)
        assert outbound_privacy.outbound_privacy_enabled() is enabled


def test_telemetry_counts_as_opted_out_while_the_setting_cannot_be_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unreadable() -> bool:
        raise RuntimeError("database is unreachable")

    monkeypatch.setattr(outbound_privacy, "outbound_privacy_enabled", unreadable)
    assert outbound_privacy.wrap_is_disabled(lambda: False)() is True


@dataclass
class _ProbeEvent:
    """A minimal telemetry event; its fields are not used by these tests."""

    session_id: str = "probe-session"


def test_telemetry_reports_opt_out_and_drops_events_when_enabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnigent import telemetry
    from omnigent.telemetry import client
    from omnigent.telemetry.request_headers import telemetry_request_headers

    monkeypatch.setattr(client, "_IS_DISABLED_CACHE", [None])
    # Upstream would report enabled here; the flag must override that answer.
    monkeypatch.setattr(client, "_compute_is_disabled", lambda: False)
    monkeypatch.setattr(client.TelemetryClient, "_ensure_started", lambda self: None)
    _set_flag(monkeypatch, enabled=True)

    assert client.is_disabled() is True
    assert telemetry.is_disabled() is True
    assert telemetry_request_headers() == {}
    telemetry_client = client.TelemetryClient()
    telemetry_client.emit(_ProbeEvent())
    assert telemetry_client._queue.qsize() == 0


def test_telemetry_keeps_the_upstream_answer_when_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnigent.telemetry import client

    monkeypatch.setattr(client, "_IS_DISABLED_CACHE", [None])
    monkeypatch.setattr(client, "_compute_is_disabled", lambda: False)
    monkeypatch.setattr(client.TelemetryClient, "_ensure_started", lambda self: None)
    _set_flag(monkeypatch, enabled=False)

    assert client.is_disabled() is False
    telemetry_client = client.TelemetryClient()
    telemetry_client.emit(_ProbeEvent())
    assert telemetry_client._queue.qsize() == 1


def test_update_check_does_nothing_when_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    from omnigent import update_check

    calls: list[str] = []
    monkeypatch.delenv(update_check._ENV_SKIP, raising=False)
    monkeypatch.setattr(update_check, "_find_repo_root", lambda: calls.append("repo"))
    monkeypatch.setattr(update_check, "_run_installed_wheel_check", lambda: calls.append("wheel"))
    monkeypatch.setattr(
        update_check,
        "_read_installed_wheel_info",
        lambda: SimpleNamespace(is_editable=False),
    )
    monkeypatch.setattr(
        update_check, "fetch_latest_version", lambda *a, **k: calls.append("fetch")
    )

    _set_flag(monkeypatch, enabled=True)
    update_check.maybe_show_update_notice()
    update_check.refresh_update_cache()
    assert calls == []

    _set_flag(monkeypatch, enabled=False)
    update_check.maybe_show_update_notice()
    assert "wheel" in calls
    update_check.refresh_update_cache()
    assert "fetch" in calls


def test_claude_terminal_env_gets_privacy_switches_only_when_enabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnigent.harnesses.claude_native import main as claude_main

    _set_flag(monkeypatch, enabled=True)
    env_on = claude_main.build_native_claude_terminal_env(None)
    assert {name: env_on[name] for name in _PRIVACY_ENV_NAMES} == (
        outbound_privacy.CLAUDE_CODE_PRIVACY_ENV
    )
    assert "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC" not in env_on
    # Upstream sets this for every native terminal; it is not a privacy switch.
    assert env_on["DISABLE_AUTOUPDATER"] == "1"

    _set_flag(monkeypatch, enabled=False)
    env_off = claude_main.build_native_claude_terminal_env(None)
    assert not (_PRIVACY_ENV_NAMES & set(env_off))


def test_claude_sdk_spawn_env_gets_privacy_switches_only_for_claude_sdk(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def original(spec: Any, harness: str, **kwargs: Any) -> dict[str, str] | None:
        return {"PATH": "upstream"}

    wrapped: Callable[..., dict[str, str] | None] = wrap_build_spawn_env(original)

    _set_flag(monkeypatch, enabled=True)
    env_sdk = wrapped(None, "claude-sdk")
    assert env_sdk is not None
    assert env_sdk["PATH"] == "upstream"
    assert {name: env_sdk[name] for name in _PRIVACY_ENV_NAMES} == (
        outbound_privacy.CLAUDE_CODE_PRIVACY_ENV
    )
    assert "DISABLE_AUTOUPDATER" not in env_sdk
    assert wrapped(None, "codex") == {"PATH": "upstream"}

    _set_flag(monkeypatch, enabled=False)
    assert wrapped(None, "claude-sdk") == {"PATH": "upstream"}


@pytest.mark.parametrize(
    ("windows", "child_env", "process_env", "expected"),
    [
        (True, {}, None, "1"),
        (True, {}, "0", "0"),
        (True, {"CLAUDE_CODE_USE_POWERSHELL_TOOL": "0"}, "1", "0"),
        (False, {}, None, None),
    ],
    ids=["windows-default", "user-process-value", "child-env-value", "not-windows"],
)
def test_claude_privacy_env_keeps_the_windows_powershell_tool_default(
    monkeypatch: pytest.MonkeyPatch,
    windows: bool,
    child_env: dict[str, str],
    process_env: str | None,
    expected: str | None,
) -> None:
    monkeypatch.setattr(outbound_privacy, "_is_windows", lambda: windows)
    if process_env is None:
        monkeypatch.delenv("CLAUDE_CODE_USE_POWERSHELL_TOOL", raising=False)
    else:
        monkeypatch.setenv("CLAUDE_CODE_USE_POWERSHELL_TOOL", process_env)
    env = {**child_env, **outbound_privacy.claude_privacy_env(child_env)}

    assert env.get("CLAUDE_CODE_USE_POWERSHELL_TOOL") == expected
    assert {name: env[name] for name in _PRIVACY_ENV_NAMES} == (
        outbound_privacy.CLAUDE_CODE_PRIVACY_ENV
    )


def test_claude_sdk_spawn_env_adds_no_powershell_default_while_privacy_is_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(outbound_privacy, "_is_windows", lambda: True)
    wrapped = wrap_build_spawn_env(lambda spec, harness, **kwargs: {})
    _set_flag(monkeypatch, enabled=False)
    assert wrapped(None, "claude-sdk") == {}


def test_claude_sdk_spawn_env_passes_an_absent_env_through(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    wrapped = wrap_build_spawn_env(lambda spec, harness, **kwargs: None)
    _set_flag(monkeypatch, enabled=True)
    assert wrapped(None, "claude-sdk") is None


def test_codex_app_server_argv_gets_privacy_overrides_when_enabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnigent.harnesses.codex_native import app_server

    def launch(**kwargs: Any) -> list[str]:
        return ["codex", *kwargs["config_overrides"]]

    wrapped = wrap_codex_app_server_argv(launch)
    _set_flag(monkeypatch, enabled=True)
    assert wrapped(
        tagged_argv0="codex",
        listen_url="ws://127.0.0.1:1",
        config_overrides=("model_provider=x",),
    ) == ["codex", "model_provider=x", "analytics.enabled=false"]

    _set_flag(monkeypatch, enabled=False)
    argv_off = app_server._build_native_codex_app_server_argv(
        tagged_argv0="codex",
        listen_url="ws://127.0.0.1:1",
        config_overrides=("model_provider=x",),
    )
    assert _codex_overrides(argv_off) == ["model_provider=x"]

    _set_flag(monkeypatch, enabled=True)
    argv_on = app_server._build_native_codex_app_server_argv(
        tagged_argv0="codex",
        listen_url="ws://127.0.0.1:1",
        config_overrides=("model_provider=x",),
    )
    assert _codex_overrides(argv_on) == ["model_provider=x", "analytics.enabled=false"]


def test_codex_provider_config_gains_privacy_overrides_for_tui_and_sdk(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def prepare(*args: Any, **kwargs: Any) -> list[str]:
        return ["model_provider=x"]

    wrapped = wrap_codex_provider_config(prepare)

    _set_flag(monkeypatch, enabled=True)
    overrides_on = asyncio.run(wrapped(Path("codex-home"), ()))
    assert overrides_on == ["model_provider=x", "analytics.enabled=false"]

    _set_flag(monkeypatch, enabled=False)
    assert asyncio.run(wrapped(Path("codex-home"), ())) == ["model_provider=x"]


@pytest.mark.parametrize(
    ("enabled", "given", "spawned"),
    [
        # Signer, brokered-gateway and CLI-owned-config sessions skip the provider config step.
        (True, ["model=x"], ["model=x", "analytics.enabled=false"]),
        (True, ["analytics.enabled=false"], ["analytics.enabled=false"]),
        (False, ["model=x"], ["model=x"]),
    ],
    ids=["skipped-provider-config", "already-added", "off"],
)
def test_every_codex_sdk_worker_spawn_gets_the_privacy_overrides_once(
    monkeypatch: pytest.MonkeyPatch, enabled: bool, given: list[str], spawned: list[str]
) -> None:
    from omnigent.inner.codex_executor import _CodexAppServerSession

    seen: list[list[str]] = []

    async def spawn(self: object, overrides: list[str], proc_env: dict[str, str]) -> None:
        seen.append(list(overrides))

    # ``codex_server_switches`` wraps it once more.
    installed = _CodexAppServerSession._spawn_and_initialize.__wrapped__
    assert installed.__code__ is wrap_codex_sdk_spawn(spawn).__code__
    _set_flag(monkeypatch, enabled=enabled)
    asyncio.run(wrap_codex_sdk_spawn(spawn)(object(), given, {}))
    assert seen == [spawned]


@pytest.mark.parametrize(
    ("stage", "harness", "command", "env", "overrides"),
    [
        (LaunchStage.WORKER_SPAWN, "claude-sdk", "", {"DISABLE_TELEMETRY": "1"}, ()),
        (LaunchStage.NATIVE_LAUNCH, "claude-native", "", {"DISABLE_TELEMETRY": "1"}, ()),
        (LaunchStage.AGENT_PROCESS, "codex", "", {}, ("analytics.enabled=false",)),
        (LaunchStage.NATIVE_LAUNCH, "codex-native", "", {}, ("analytics.enabled=false",)),
        (LaunchStage.AGENT_PROCESS, "copilot", "", {"COPILOT_TELEMETRY_DISABLED": "true"}, ()),
        (
            LaunchStage.AGENT_PROCESS,
            "acp",
            "copilot --acp",
            {"COPILOT_TELEMETRY_DISABLED": "true"},
            (),
        ),
        (LaunchStage.AGENT_PROCESS, "acp", "goose acp", None, None),
        (LaunchStage.WORKER_SPAWN, "codex", "", None, None),
        (LaunchStage.AGENT_PROCESS, "claude-sdk", "", None, None),
        (LaunchStage.NATIVE_LAUNCH, "copilot", "", None, None),
    ],
)
def test_privacy_contributes_each_harness_its_own_switch_only_while_enabled(
    monkeypatch: pytest.MonkeyPatch,
    stage: LaunchStage,
    harness: str,
    command: str,
    env: dict[str, str] | None,
    overrides: tuple[str, ...] | None,
) -> None:
    executor = SimpleNamespace(_config=SimpleNamespace(command=command))
    request = LaunchRequest(stage, harness, harness, None, {}, executor=executor)

    _set_flag(monkeypatch, enabled=True)
    contribution = outbound_privacy.launch_contribution(request)
    if env is None:
        assert contribution is None
    else:
        assert contribution is not None
        assert {name: contribution.env[name] for name in env} == env
        assert contribution.config_overrides == overrides

    _set_flag(monkeypatch, enabled=False)
    assert outbound_privacy.launch_contribution(request) is None

    _set_flag(monkeypatch, enabled=True)
    assert outbound_privacy.launch_contribution(request) == contribution


def test_databricks_sdk_fallback_is_skipped_when_enabled(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from omnigent.inner import databricks_executor

    sdk_calls: list[dict[str, Any]] = []

    def failing_sdk_auth(**kwargs: Any) -> Any:
        sdk_calls.append(kwargs)
        raise ValueError("no SDK auth in this test")

    monkeypatch.setattr(databricks_executor, "_resolve_databricks_auth", failing_sdk_auth)
    caplog.set_level(logging.INFO, logger=databricks_executor.logger.name)
    source = databricks_executor._ReusedDatabricksTokenSource()

    _set_flag(monkeypatch, enabled=True)
    assert source._resolve() is None
    assert sdk_calls == []
    assert "Databricks SDK auth unavailable" not in caplog.text

    _set_flag(monkeypatch, enabled=False)
    assert source._resolve() is None
    assert sdk_calls == [{}]
    assert "Databricks SDK auth unavailable" in caplog.text


def test_adopted_databricks_auth_still_serves_tokens_when_enabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnigent.inner import databricks_executor

    def sdk_must_not_run(**kwargs: Any) -> Any:
        pytest.fail("the Databricks SDK was called while outbound privacy is on")

    monkeypatch.setattr(databricks_executor, "_resolve_databricks_auth", sdk_must_not_run)
    _set_flag(monkeypatch, enabled=True)
    stored_auth = SimpleNamespace(
        current_token=lambda: "stored-token",
        profile_name=None,
        resolved_config_file=databricks_executor._databrickscfg_fingerprint(),
        resolved_workspace_host=None,
    )
    source = databricks_executor._ReusedDatabricksTokenSource()
    source.adopt(stored_auth)  # type: ignore[arg-type]

    assert source.current_token() == "stored-token"


def test_ambient_databricks_client_discovery_is_skipped_when_enabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str | None] = []

    def original(profile: str | None = None) -> str:
        calls.append(profile)
        return "credentials"

    wrapped = outbound_privacy.wrap_read_databrickscfg(original)
    monkeypatch.delenv("DATABRICKS_CONFIG_PROFILE", raising=False)

    _set_flag(monkeypatch, enabled=True)
    assert wrapped(None) is None
    assert wrapped() is None
    assert calls == []

    _set_flag(monkeypatch, enabled=False)
    assert wrapped(None) == "credentials"
    assert calls == [None]


def test_named_databricks_profile_still_resolves_while_enabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str | None] = []

    def original(profile: str | None = None) -> str:
        calls.append(profile)
        return "credentials"

    wrapped = outbound_privacy.wrap_read_databrickscfg(original)
    _set_flag(monkeypatch, enabled=True)
    monkeypatch.delenv("DATABRICKS_CONFIG_PROFILE", raising=False)
    assert wrapped("work") == "credentials"

    monkeypatch.setenv("DATABRICKS_CONFIG_PROFILE", "work")
    assert wrapped(None) == "credentials"
    assert calls == ["work", None]


def test_chat_reads_the_databricks_privacy_wrapper(monkeypatch: pytest.MonkeyPatch) -> None:
    from omnigent import chat
    from omnigent.inner import databricks_executor

    _set_flag(monkeypatch, enabled=True)
    monkeypatch.delenv("DATABRICKS_CONFIG_PROFILE", raising=False)
    assert chat._read_databrickscfg is not databricks_executor._read_databrickscfg
    assert chat._read_databrickscfg(None) is None
