"""The host's Claude auto-compaction window and the guards on the client label."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from omnigent._fork import claude_usage
from omnigent._fork.claude_usage import CLAUDE_WINDOW_ENV, LABEL_SETTING, WINDOW_SETTING
from omnigent.harnesses.claude_native import main as claude_main
from omnigent.host import connect
from omnigent.inner.claude_sdk_executor import ClaudeSDKExecutor
from omnigent.model_routes import PreparedRoute
from omnigent.onboarding import ambient, harness_install
from omnigent.runtime.harnesses.process_manager import _build_harness_spawn_env
from omnigent.runtime.launch_contributions import (
    LaunchRequest,
    LaunchStage,
    wrap_build_spawn_env,
)
from tests._helpers.mcp_disabled_servers import isolate_claude_settings

LABEL = "omnigent"


@pytest.fixture(autouse=True)
def claude_login(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """A host signed in with a Claude subscription, with no other Claude configuration."""
    isolate_claude_settings(monkeypatch, tmp_path)
    for name in (
        WINDOW_SETTING,
        LABEL_SETTING,
        CLAUDE_WINDOW_ENV,
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_AUTH_TOKEN",
        "ANTHROPIC_BASE_URL",
        "CLAUDE_CODE_ENTRYPOINT",
        "CLAUDE_CODE_OAUTH_TOKEN",
        *claude_main._CLAUDE_TRANSPORT_FLAGS,
    ):
        monkeypatch.delenv(name, raising=False)
    credentials = tmp_path / "credentials.json"
    login = {"claudeAiOauth": {"accessToken": "fixture", "refreshToken": "fixture"}}
    credentials.write_text(json.dumps(login), encoding="utf-8")
    monkeypatch.setattr(ambient, "_claude_credentials_path", lambda: credentials)
    monkeypatch.setattr(harness_install, "harness_cli_logged_in", lambda *_: False)
    claude_usage._warn_once.cache_clear()
    return credentials


def _sdk_worker_env(**built: str) -> dict[str, str]:
    """The environment a claude-sdk worker starts with when upstream built *built*."""
    build = wrap_build_spawn_env(lambda spec, harness, **kwargs: dict(built))
    return _build_harness_spawn_env(build(None, "claude-sdk", session_id="s1"))


def _native_env() -> dict[str, str]:
    return claude_main.build_native_claude_terminal_env(None)


def _runner_env(host_env: dict[str, str]) -> dict[str, str]:
    return connect._build_runner_env(
        host_env, server_url="", runner_id="", binding_token="", workspace="", parent_pid=0
    )


@pytest.fixture
def host_env(monkeypatch: pytest.MonkeyPatch) -> Callable[..., dict[str, str]]:
    """Import-time host state: the runner environment of a host started with *variables*."""

    def start(**variables: str) -> dict[str, str]:
        for name, value in variables.items():
            monkeypatch.setenv(name, value)
        prefixes = claude_usage._forwarded_names(("LC_",), connect)
        monkeypatch.setattr(connect, "_RUNNER_ENV_ALLOWLIST_PREFIXES", prefixes)
        return _runner_env(variables)

    return start


def test_nothing_configured_changes_no_launch() -> None:
    upstream = claude_main.build_native_claude_terminal_env.__fork_original__(None)
    for stage, harness in claude_usage._LAUNCHES:
        request = LaunchRequest(stage, harness, harness, None, upstream)
        assert claude_usage.launch_contribution(request) is None
    assert CLAUDE_WINDOW_ENV not in _sdk_worker_env()
    assert CLAUDE_WINDOW_ENV not in _native_env()


def test_a_host_without_the_setting_forwards_no_explicit_window() -> None:
    assert claude_usage._forwarded_names((), connect) == (WINDOW_SETTING,)
    assert WINDOW_SETTING in connect._RUNNER_ENV_ALLOWLIST_PREFIXES
    assert _runner_env({CLAUDE_WINDOW_ENV: "200000"}) == _runner_env({})


def test_the_host_setting_reaches_both_harnesses(
    host_env: Callable[..., dict[str, str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(WINDOW_SETTING, host_env(**{WINDOW_SETTING: " 300000 "})[WINDOW_SETTING])

    assert _sdk_worker_env()[CLAUDE_WINDOW_ENV] == "300000"
    assert _native_env()[CLAUDE_WINDOW_ENV] == "300000"


def test_a_window_set_explicitly_on_the_host_wins(
    host_env: Callable[..., dict[str, str]],
) -> None:
    explicit = {WINDOW_SETTING: "300000", CLAUDE_WINDOW_ENV: "200000"}
    assert explicit.items() <= host_env(**explicit).items()

    assert _sdk_worker_env()[CLAUDE_WINDOW_ENV] == "200000"
    assert _native_env()[CLAUDE_WINDOW_ENV] == "200000"


def test_a_window_the_launch_already_carries_wins(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(WINDOW_SETTING, "300000")
    monkeypatch.setenv(LABEL_SETTING, LABEL)
    assert _sdk_worker_env(**{CLAUDE_WINDOW_ENV: "150000"})[CLAUDE_WINDOW_ENV] == "150000"


@pytest.mark.parametrize("value", ["99999", "0", "-1", "200k", "4e5", "400_000", "auto"])
def test_an_invalid_window_is_reported_once_and_not_applied(
    value: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv(WINDOW_SETTING, value)
    with caplog.at_level(logging.WARNING, logger=claude_usage.__name__):
        assert CLAUDE_WINDOW_ENV not in _sdk_worker_env()
        assert CLAUDE_WINDOW_ENV not in _native_env()
    (message,) = [r.getMessage() for r in caplog.records if r.name == claude_usage.__name__]
    assert f"Ignoring {WINDOW_SETTING}={value!r}" in message
    assert "at least 100000" in message


def _sent_label(worker_env: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> str | None:
    """The label the executor in a worker started with *worker_env* gives the CLI."""
    monkeypatch.setenv(LABEL_SETTING, worker_env[LABEL_SETTING])
    return ClaudeSDKExecutor()._extra_env.get("CLAUDE_CODE_ENTRYPOINT")


@pytest.mark.parametrize(("setting", "window"), [(None, "400000"), ("300000", "300000")])
def test_a_label_on_a_subscription_login_is_kept_with_a_window(
    setting: str | None, window: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(LABEL_SETTING, LABEL)
    if setting is not None:
        monkeypatch.setenv(WINDOW_SETTING, setting)

    env = _sdk_worker_env()

    assert env[CLAUDE_WINDOW_ENV] == window
    assert _sent_label(env, monkeypatch) == LABEL


def test_a_setup_token_counts_as_a_subscription_login(
    claude_login: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    claude_login.unlink()
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "fixture")
    monkeypatch.setenv(LABEL_SETTING, LABEL)
    assert _sdk_worker_env()[LABEL_SETTING] == LABEL


def test_the_label_does_not_touch_native_sessions(monkeypatch: pytest.MonkeyPatch) -> None:
    before = _native_env()
    monkeypatch.setenv(LABEL_SETTING, LABEL)
    assert _native_env() == before


def _assert_dropped(
    env: dict[str, str],
    reason: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    assert CLAUDE_WINDOW_ENV not in env
    assert _sent_label(env, monkeypatch) is None
    (message,) = [r.getMessage() for r in caplog.records if r.name == claude_usage.__name__]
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
        ({"env": {"ANTHROPIC_BASE_URL": "https://gateway.example.com"}}, "custom base URL"),
    ],
    ids=["key-helper", "api-key", "base-url"],
)
def test_the_label_is_dropped_for_credentials_in_claude_settings(
    settings: dict[str, Any],
    reason: str,
    source: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    name = "claude-config/settings.json" if source == "user" else "managed/managed-settings.json"
    path = tmp_path / name
    path.parent.mkdir()
    path.write_text(json.dumps(settings), encoding="utf-8")
    monkeypatch.setenv(LABEL_SETTING, LABEL)
    _assert_dropped(_sdk_worker_env(), reason, monkeypatch, caplog)


def test_the_label_is_dropped_for_a_base_url_in_the_environment(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://gateway.example.com")
    monkeypatch.setenv(LABEL_SETTING, LABEL)
    _assert_dropped(_sdk_worker_env(), "custom base URL", monkeypatch, caplog)


def test_the_label_is_dropped_without_a_subscription_login(
    claude_login: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    claude_login.unlink()
    monkeypatch.setenv("ANTHROPIC_API_KEY", "secret")
    monkeypatch.setenv(LABEL_SETTING, LABEL)
    _assert_dropped(_sdk_worker_env(), "no Claude subscription login", monkeypatch, caplog)


def test_the_label_is_dropped_on_a_managed_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(LABEL_SETTING, LABEL)
    route = PreparedRoute("managed-connection", "claude")
    request = LaunchRequest(
        LaunchStage.WORKER_SPAWN, "claude-sdk", "claude-sdk", "s1", {}, route=route
    )
    contribution = claude_usage.launch_contribution(request)
    assert contribution is not None
    assert contribution.env == {LABEL_SETTING: ""}


@pytest.mark.parametrize("label", ["cli", "claude-vscode", "claude-desktop", " CLI "])
def test_a_label_of_anthropic_s_own_clients_is_refused(
    label: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv(LABEL_SETTING, label)
    _assert_dropped(_sdk_worker_env(), "Anthropic's own clients", monkeypatch, caplog)


@pytest.mark.parametrize(
    ("choose", "central", "local", "invalid"),
    [
        (claude_usage.chosen_window, 250000, "300000", "200k"),
        (claude_usage.chosen_label, "team-label", LABEL, "cli"),
    ],
    ids=["window", "label"],
)
def test_an_enforced_value_beats_the_host_s_and_is_validated_the_same_way(
    choose: Callable[[object | None, str | None], str | None],
    central: object,
    local: str,
    invalid: str,
) -> None:
    assert choose(central, local) == str(central)
    assert choose(central, None) == str(central)
    assert choose(None, local) == local
    assert choose(None, None) is None
    assert choose(invalid, local) is None


@pytest.mark.parametrize("value", ["", "  ", "two\nlines", "Claude-Desktop"])
def test_a_label_that_cannot_be_sent_is_refused_when_it_is_saved(value: str) -> None:
    with pytest.raises(ValueError, match=r"printable text|own clients"):
        claude_usage.validate_label(value)


@pytest.mark.parametrize("value", [True, 99_999, 250000.5, "1M"])
def test_a_window_that_cannot_be_used_is_refused_when_it_is_saved(value: object) -> None:
    with pytest.raises(ValueError, match="whole number of tokens, at least 100000"):
        claude_usage.validate_window(value)
