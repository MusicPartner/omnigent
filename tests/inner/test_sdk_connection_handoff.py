"""The Claude SDK and Codex SDK harnesses apply the runner's connection handoff."""

from __future__ import annotations

import json
import os
from types import SimpleNamespace

import pytest

from omnigent.inner import sdk_connection_handoff as handoff
from omnigent.inner.executor import ExecutorConfig
from omnigent.inner.sdk_connection_handoff import HANDOFF_ENV, SdkConnectionError

KEY = "sk-fixture-1234567890"
CLAUDE_ENV = {
    "ANTHROPIC_BASE_URL": "https://gateway.example.com/anthropic",
    "ANTHROPIC_AUTH_TOKEN": KEY,
    "ANTHROPIC_API_KEY": "",
}


@pytest.fixture(autouse=True)
def _reset() -> None:
    handoff._pinned_settings_env.clear()


def test_an_unrouted_session_has_no_handoff() -> None:
    environ = {"ANTHROPIC_API_KEY": "ambient"}
    assert handoff.take_handoff(environ) is None
    assert environ == {"ANTHROPIC_API_KEY": "ambient"}


@pytest.mark.parametrize(
    "raw", ["not json", "[]", '{"family": "gemini", "env": {}}', '{"family": "claude"}']
)
def test_an_unreadable_handoff_refuses_the_session(raw: str) -> None:
    environ = {HANDOFF_ENV: raw}
    with pytest.raises(SdkConnectionError, match="The agent was not started"):
        handoff.take_handoff(environ)
    assert HANDOFF_ENV not in environ


def test_the_key_is_not_in_the_handoff_repr() -> None:
    environ = handoff.handoff_env("claude", CLAUDE_ENV)
    assert KEY not in repr(handoff.take_handoff(environ))


def test_the_claude_wrapper_replaces_ambient_credentials_and_pins_the_endpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pinned = {"ANTHROPIC_BASE_URL": CLAUDE_ENV["ANTHROPIC_BASE_URL"]}
    environ = {
        "ANTHROPIC_BASE_URL": "https://other.example.com",
        "ANTHROPIC_API_KEY": "ambient-key",
        "CLAUDE_CODE_OAUTH_TOKEN": "ambient-oauth",
        "CLAUDE_CODE_USE_BEDROCK": "1",
        "UNRELATED": "kept",
        **handoff.handoff_env("claude", CLAUDE_ENV, settings_env=pinned),
    }
    monkeypatch.setattr(os, "environ", environ)
    seen: dict[str, str] = {}

    executor = SimpleNamespace(run_turn=lambda *args: args)

    def original() -> SimpleNamespace:
        seen.update(environ)
        return executor

    assert handoff.wrap_build_claude_sdk_executor(original)() is executor
    assert seen == {**CLAUDE_ENV, "UNRELATED": "kept"}
    assert handoff._pinned_settings_env == pinned


def test_a_connection_on_the_own_login_keeps_its_token(monkeypatch: pytest.MonkeyPatch) -> None:
    pinned = {"ANTHROPIC_AUTH_TOKEN": "", "ANTHROPIC_API_KEY": ""}
    environ = {
        "CLAUDE_CODE_OAUTH_TOKEN": "own-login",
        "ANTHROPIC_API_KEY": "ambient-key",
        **handoff.handoff_env("claude", {}, settings_env=pinned),
    }
    monkeypatch.setattr(os, "environ", environ)
    handoff.wrap_build_claude_sdk_executor(lambda: SimpleNamespace(run_turn=None))()
    assert environ == {"CLAUDE_CODE_OAUTH_TOKEN": "own-login"}


def test_the_settings_payload_gets_the_pin_and_no_key_helper_only_when_routed() -> None:
    wrapped = handoff.wrap_claude_settings_payload(
        lambda: json.dumps({"apiKeyHelper": "x", "env": {"A": "1"}})
    )
    assert json.loads(wrapped()) == {"apiKeyHelper": "x", "env": {"A": "1"}}
    handoff._pinned_settings_env.update({"ANTHROPIC_BASE_URL": "https://gateway.example.com"})
    assert json.loads(wrapped()) == {
        "apiKeyHelper": "",
        "env": {"A": "1", "ANTHROPIC_BASE_URL": "https://gateway.example.com"},
    }
    nothing = handoff.wrap_claude_settings_payload(lambda: None)
    assert json.loads(nothing()) == {
        "apiKeyHelper": "",
        "env": {"ANTHROPIC_BASE_URL": "https://gateway.example.com"},
    }


def test_the_codex_wrapper_gives_the_executor_its_key_and_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    overrides = ('model_provider="omnigent_managed"',)
    environ = handoff.handoff_env(
        "codex", {"OMNIGENT_MANAGED_CONNECTION_KEY": KEY}, config_overrides=overrides
    )
    monkeypatch.setattr(os, "environ", environ)
    executor = SimpleNamespace(
        _env={"OPENAI_BASE_URL": "https://other.example.com", "OPENAI_API_KEY": "ambient"},
        _codex_config_overrides=["features.x=false"],
        run_turn=lambda *args: args,
    )

    assert handoff.wrap_build_codex_executor(lambda: executor)() is executor
    assert executor._env == {"OMNIGENT_MANAGED_CONNECTION_KEY": KEY}
    assert executor._codex_config_overrides == ["features.x=false", *overrides]
    assert HANDOFF_ENV not in environ


def test_an_executor_built_again_after_a_failed_turn_keeps_the_connection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fresh() -> SimpleNamespace:
        return SimpleNamespace(
            _env={"OPENAI_API_KEY": "ambient"},
            _codex_config_overrides=[],
            run_turn=lambda _messages, _tools, _system, config: config.model,
        )

    config = ExecutorConfig(model="gpt-5-mini")
    models = [{"id": "openai:gpt-5-mini"}]
    codex_env = {"OMNIGENT_MANAGED_CONNECTION_KEY": KEY}
    monkeypatch.setattr(
        os,
        "environ",
        handoff.handoff_env("codex", codex_env, config_overrides=("a=1",), models=models),
    )
    build = handoff.wrap_build_codex_executor(fresh)
    for executor in (build(), build()):
        assert executor._env == codex_env
        assert executor._codex_config_overrides == ["a=1"]
        assert executor.run_turn([], [], "", config) == "openai:gpt-5-mini"

    monkeypatch.setattr(
        os, "environ", handoff.handoff_env("claude", CLAUDE_ENV, models=[{"id": "gw/opus-5"}])
    )
    build = handoff.wrap_build_claude_sdk_executor(fresh)
    first, second = (build().run_turn([], [], "", ExecutorConfig(model="opus-5")) for _ in "12")
    assert first == second == "gw/opus-5"


def test_the_codex_wrapper_leaves_an_unrouted_executor_alone() -> None:
    executor = SimpleNamespace(_env={"OPENAI_BASE_URL": "kept"}, _codex_config_overrides=[])
    assert handoff.wrap_build_codex_executor(lambda: executor)() is executor
    assert executor._env == {"OPENAI_BASE_URL": "kept"}
    assert executor._codex_config_overrides == []


@pytest.mark.parametrize("use_connection_catalog", [False, True])
def test_only_inference_key_codex_handoff_sets_a_private_catalog(
    monkeypatch: pytest.MonkeyPatch, use_connection_catalog: bool
) -> None:
    model = "openai:gpt-5-mini"
    monkeypatch.setattr(
        os,
        "environ",
        handoff.handoff_env(
            "codex", {}, models=[{"id": model}], codex_project_catalog=use_connection_catalog
        ),
    )
    executor = SimpleNamespace(
        _env={},
        _codex_config_overrides=[],
        _app_session_factory=SimpleNamespace,
        run_turn=lambda *args: args,
    )
    handoff.wrap_build_codex_executor(lambda: executor)()
    session = executor._app_session_factory()
    assert getattr(session, "project_catalog_models", None) == (
        (model,) if use_connection_catalog else None
    )
