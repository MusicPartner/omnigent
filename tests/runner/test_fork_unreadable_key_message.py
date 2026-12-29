"""The chat names a key that cannot be read; any other failure keeps the pointer to the log."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnigent.errors import ErrorCode, HarnessConfigurationError, OmnigentError
from omnigent.runner.app import _session_event_queues_ref
from omnigent.runner.app_support import _client_safe_error_detail
from omnigent.runner.native import orchestration
from omnigent.runtime import workflow
from omnigent.spec.types import AgentSpec, ExecutorSpec, LLMConfig
from tests.runner.conftest import _build_app_for_spec, _runner_client

_VARIABLE = "TEAM_GATEWAY_KEY"


@pytest.fixture(autouse=True)
def _isolate(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("OMNIGENT_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("OMNIGENT_DISABLE_KEYRING", "1")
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


@pytest.mark.parametrize(
    "ref", [{"github_token_ref": f"env:{_VARIABLE}"}, {"github_token": f"${_VARIABLE}"}]
)
def test_a_stored_key_without_its_variable_is_named(tmp_path: Path, ref: dict[str, str]) -> None:
    _config(tmp_path, {"copilot": ref})

    for message in _shown(_refusal(lambda: workflow._build_copilot_spawn_env(_spec("copilot")))):
        assert message.startswith("The copilot key stored in config.yaml cannot be read.")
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


_UNUSABLE_COPILOT: dict[str, Any] = {
    **_provider({"api_key": "made-up-key", "wire_api": "private"}),
    "copilot": {"backend": "provider", "provider": "team", "github_token_ref": "keychain:copilot"},
}


@pytest.mark.parametrize(
    ("harness", "config", "named"),
    [
        ("codex", _provider({"api_key": "key$private"}), "providers.team.openai.api_key"),
        ("codex", _provider({"api_key": f"${_VARIABLE}"}), "providers.team.openai.api_key"),
        ("claude-sdk", _provider({"api_key_ref": "key$private"}), "key reference"),
        (
            "openai-agents-sdk",
            {"auth": {"type": "api_key", "api_key": "key$private"}},
            "auth in config.yaml",
        ),
        ("copilot", {"copilot": {"github_token": "key$private"}}, "The copilot key"),
        ("copilot", _UNUSABLE_COPILOT, "The provider 'team' selected for Copilot"),
    ],
    ids=["inline", "variable", "reference", "global", "stored", "copilot-provider"],
)
async def test_a_part_of_a_key_is_never_shown(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    harness: str,
    config: dict[str, Any],
    named: str,
) -> None:
    """Upstream's texts quote what follows a ``$``; a session creation shows the whole text."""
    monkeypatch.setenv(_VARIABLE, "key$private")
    _config(tmp_path, config)
    events: asyncio.Queue[Any] = asyncio.Queue()
    monkeypatch.setitem(_session_event_queues_ref, "conv_1", events)
    app, _ = await _build_app_for_spec(_spec(harness))

    async with _runner_client(app) as client:
        response = await client.post(
            "/v1/sessions", json={"session_id": "conv_1", "agent_id": "agent_1"}
        )

    assert response.status_code == 400
    published = []
    while not events.empty():
        published.append(events.get_nowait())
    failed = [event for event in published if event and event.get("status") == "failed"]
    assert named in failed[0]["error"]["message"]
    assert "private" not in response.text + repr(published)


@pytest.mark.parametrize("key", [f"${_VARIABLE}", f"${{{_VARIABLE}}}", f"key${_VARIABLE}"])
@pytest.mark.parametrize("harness", ["codex", "copilot"])
def test_an_inline_key_with_an_empty_variable_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, harness: str, key: str
) -> None:
    monkeypatch.setenv(_VARIABLE, "")
    copilot = {"copilot": {"backend": "provider", "provider": "team"}}
    _config(tmp_path, {**_provider({"api_key": key}), **copilot})
    build = getattr(workflow, f"_build_{harness}_spawn_env")

    for message in _shown(_refusal(lambda: build(_spec(harness)))):
        assert "providers.team.openai.api_key" in message
        # A text before the name is a part of a key, and then the name can be one too.
        assert (_VARIABLE in message) == (not key.startswith("key"))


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


def _titles() -> list[tuple[Exception, str]]:
    from omnigent._fork.codex_config_reading import CodexConfigUnreadableError
    from omnigent.project_connections import ProjectConnectionError
    from omnigent.runtime.strict_secrets import UnreadableKeyError

    return [
        (CodexConfigUnreadableError("config.toml"), "Codex can't read its configuration file."),
        (UnreadableKeyError("Set it."), "This session can't start: a key can't be read."),
        (
            ProjectConnectionError("Choose another."),
            "This session can't start: its model connection can't be used.",
        ),
    ]


def test_another_exceptions_title_is_not_the_heading() -> None:
    import pydantic

    class PrivateSettings(pydantic.BaseModel):
        port: int

    # A pydantic error's ``title`` is the name of the class.
    with pytest.raises(pydantic.ValidationError) as invalid:
        PrivateSettings.model_validate({"port": "x"})
    payload = orchestration._native_terminal_start_error_payload(
        invalid.value, "Codex", session_id="conv_1"
    )
    assert "title" not in payload


@pytest.mark.parametrize(("refusal", "title"), _titles())
def test_a_start_failure_keeps_its_title_live_and_after_a_reload(
    monkeypatch: pytest.MonkeyPatch, refusal: Exception, title: str
) -> None:
    import httpx

    from omnigent.runtime import session_stream
    from omnigent.server.routes._sessions import orchestration as server

    payload = orchestration._native_terminal_start_error_payload(
        refusal, "Codex", session_id="conv_1"
    )
    assert payload["title"] == title

    outcome = server._native_terminal_failure_from_runner_response(
        httpx.Response(412, json={"error": payload}), display_name="Codex"
    )
    assert outcome.error.title == title  # the saved item, read after a reload

    events: list[dict[str, Any]] = []
    monkeypatch.setattr(session_stream, "publish", lambda _id, event: events.append(event))
    server._publish_error_event("conv_1", outcome.error)
    assert events[0]["error"]["detail"] == {"title": title}
