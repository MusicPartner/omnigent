"""The chat names a key that cannot be read; any other failure keeps the pointer to the log."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnigent.errors import ErrorCode, HarnessConfigurationError, OmnigentError
from omnigent.runner.app_support import _client_safe_error_detail
from omnigent.runner.native import orchestration
from omnigent.runtime import workflow
from omnigent.spec.types import AgentSpec, ExecutorSpec, LLMConfig

_VARIABLE = "TEAM_GATEWAY_KEY"


@pytest.fixture(autouse=True)
def _isolate(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("OMNIGENT_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("OMNIGENT_DISABLE_KEYRING", "1")
    monkeypatch.setenv("OMNIGENT_FEATURES", "credentials_fail_closed")
    monkeypatch.setattr(orchestration, "native_terminal_supported", lambda: True)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    for name in (_VARIABLE, "CODEX_HOME", "GH_TOKEN", "GITHUB_TOKEN", "COPILOT_GITHUB_TOKEN"):
        monkeypatch.delenv(name, raising=False)


def _spec(harness: str) -> AgentSpec:
    return AgentSpec(
        spec_version=1,
        name="test-agent",
        instructions="Test.",
        executor=ExecutorSpec(type="omnigent", config={"harness": harness}, model="model-a"),
        llm=LLMConfig(model="model-a"),
    )


def _config(folder: Path, content: dict[str, Any]) -> None:
    (folder / "config.yaml").write_text(yaml.safe_dump(content), encoding="utf-8")


def _provider(key: dict[str, str]) -> dict[str, Any]:
    family = {"base_url": "https://gateway.example.com/v1", "models": {"default": "model-a"}}
    return {
        "providers": {
            "team": {
                "kind": "gateway",
                "default": True,
                "openai": {**family, **key},
                "anthropic": {**family, **key},
            }
        }
    }


def _refusal(start: Callable[[], Any]) -> Exception:
    with pytest.raises(Exception) as refused:
        start()
    return refused.value


def _shown(refusal: Exception) -> list[str]:
    """The chat's text of a failed start: without a terminal, then in one."""
    payload = orchestration._native_terminal_start_error_payload(
        refusal, "Codex", session_id="conv_1"
    )
    return [_client_safe_error_detail(refusal, context="turn setup"), payload["message"]]


@pytest.mark.parametrize("harness", ["copilot", "cursor", "antigravity"])
def test_a_stored_key_without_its_variable_is_named(tmp_path: Path, harness: str) -> None:
    field = "github_token_ref" if harness == "copilot" else "api_key_ref"
    _config(tmp_path, {harness: {field: f"env:{_VARIABLE}"}})
    build = getattr(workflow, f"_build_{harness}_spawn_env")

    for message in _shown(_refusal(lambda: build(_spec(harness)))):
        assert message.startswith(f"The {harness} key stored in config.yaml cannot be read.")
        assert f"${_VARIABLE}" in message


@pytest.mark.parametrize(
    "key", [{"api_key_ref": f"env:{_VARIABLE}"}, {"api_key": f"${{{_VARIABLE}}}"}]
)
@pytest.mark.parametrize("harness", ["claude_sdk", "codex", "copilot"])
def test_a_provider_key_without_its_variable_is_named(
    tmp_path: Path, harness: str, key: dict[str, str]
) -> None:
    config = _provider(key)
    if harness == "copilot":
        config["copilot"] = {"backend": "provider", "provider": "team"}
    _config(tmp_path, config)
    build = getattr(workflow, f"_build_{harness}_spawn_env")

    for message in _shown(_refusal(lambda: build(_spec(harness.replace("_", "-"))))):
        assert _VARIABLE in message.split("runner log")[0], message


@pytest.mark.parametrize("harness", ["claude", "codex"])
def test_a_terminal_names_the_variable_of_its_provider(tmp_path: Path, harness: str) -> None:
    config = _provider({"api_key_ref": f"env:{_VARIABLE}"})
    # Codex never replaces a provider that is bound to it by the person's own login.
    config["inference"] = {"harnesses": {"codex-native": {"provider": "team"}}}
    _config(tmp_path, config)

    def start() -> Any:
        if harness == "codex":
            from omnigent.harnesses.codex_native.app_server import resolve_native_codex_launch

            return resolve_native_codex_launch(model=None)
        from omnigent.harnesses.claude_native.main import _provider_config_for_native_claude
        from omnigent.onboarding.provider_config import load_config, load_providers

        return _provider_config_for_native_claude(load_providers(load_config())["team"])

    assert f"${_VARIABLE}" in _shown(_refusal(start))[1]


def test_a_missing_stored_secret_is_named(tmp_path: Path) -> None:
    _config(tmp_path, _provider({"api_key_ref": "keychain:team-key"}))
    for message in _shown(_refusal(lambda: workflow._build_codex_spawn_env(_spec("codex")))):
        assert "'team-key'" in message


def test_a_part_of_a_key_is_never_shown(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A key can hold a ``$``: upstream's text then quotes the rest as an unknown variable."""
    monkeypatch.setenv(_VARIABLE, "key$private")
    for key in ({"api_key": f"${_VARIABLE}"}, {"api_key": "key$private"}):
        _config(tmp_path, _provider(key))
        refusal = _refusal(lambda: workflow._build_codex_spawn_env(_spec("codex")))
        assert "private" in str(refusal)  # in the runner's log only
        for message in _shown(refusal):
            assert "private" not in message
            assert "runner log" in message


def test_an_unusable_copilot_provider_is_named_without_its_entry(tmp_path: Path) -> None:
    config: dict[str, Any] = {
        "providers": {"team": {"kind": "key", "openai": {"api_key": "made-up-key"}}},
        "copilot": {
            "backend": "provider",
            "provider": "team",
            "github_token_ref": "keychain:copilot",
        },
    }
    _config(tmp_path, config)
    refusal = _refusal(lambda: workflow._build_copilot_spawn_env(_spec("copilot")))
    assert "base_url is required" in str(refusal)
    for message in _shown(refusal):
        assert "The provider 'team' selected for Copilot cannot be used" in message
        assert "base_url" not in message


def test_only_a_known_refusal_is_shown() -> None:
    """The class that may pass is upstream's ``HarnessConfigurationError``."""
    known = HarnessConfigurationError("Set the key.", diagnostic="private: C:/secret/path")
    for message in _shown(known):
        assert message.startswith("Set the key.")
        assert "private" not in message

    for other in (
        OmnigentError("private: C:/secret/path", code=ErrorCode.INVALID_INPUT),
        RuntimeError("private: C:/secret/path"),
    ):
        for message in _shown(other):
            assert "private" not in message
            assert "runner log" in message
