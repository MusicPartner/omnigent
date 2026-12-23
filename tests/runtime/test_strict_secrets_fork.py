"""A configured credential that is empty or unreadable blocks the spawn."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from omnigent.errors import OmnigentError
from omnigent.onboarding.provider_config import resolve_secret
from omnigent.runtime import strict_secrets
from omnigent.runtime.strict_secrets import empty_references, require_secret_value
from omnigent.runtime.workflow import (
    _build_antigravity_spawn_env,
    _build_copilot_spawn_env,
    _build_cursor_spawn_env,
    _build_openai_agents_sdk_spawn_env,
    _load_global_auth,
)
from omnigent.spec.parser import expand_env_vars
from omnigent.spec.types import AgentSpec, ApiKeyAuth, ExecutorSpec, LLMConfig

_AMBIENT = {
    "cursor": "CURSOR_API_KEY",
    "copilot": "GH_TOKEN",
    "antigravity": "GEMINI_API_KEY",
}
_STORED_BLOCK = {
    "cursor": {"cursor": {"api_key_ref": "env:STORED_KEY_SOURCE"}},
    "copilot": {"copilot": {"github_token_ref": "env:STORED_KEY_SOURCE"}},
    "antigravity": {"antigravity": {"api_key_ref": "env:STORED_KEY_SOURCE"}},
}
_BUILDERS = {
    "cursor": (_build_cursor_spawn_env, "HARNESS_CURSOR_API_KEY"),
    "copilot": (_build_copilot_spawn_env, "HARNESS_COPILOT_GITHUB_TOKEN"),
    "antigravity": (_build_antigravity_spawn_env, "HARNESS_ANTIGRAVITY_API_KEY"),
}


@pytest.fixture(autouse=True)
def _isolate(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("OMNIGENT_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("OMNIGENT_DISABLE_KEYRING", "1")
    monkeypatch.delenv("OMNIGENT_FEATURES", raising=False)
    monkeypatch.delenv("STORED_KEY_SOURCE", raising=False)
    for name in (
        *_AMBIENT.values(),
        "COPILOT_GITHUB_TOKEN",
        "GITHUB_TOKEN",
        "ANTIGRAVITY_API_KEY",
    ):
        monkeypatch.delenv(name, raising=False)


def _spec(harness: str, auth: ApiKeyAuth | None = None) -> AgentSpec:
    return AgentSpec(
        spec_version=1,
        name="test-agent",
        instructions="Test.",
        executor=ExecutorSpec(
            type="omnigent", config={"harness": harness}, model="model-a", auth=auth
        ),
        llm=LLMConfig(model="model-a"),
    )


def test_empty_references_names_only_variables_set_to_blank() -> None:
    environ = {"EMPTY": "", "BLANK": "  \n", "SET": "value"}
    assert empty_references("${EMPTY}-$BLANK-${SET}-${UNSET}", environ) == ["EMPTY", "BLANK"]


def test_a_spec_value_referencing_an_empty_variable_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SPEC_TOKEN", "")
    with pytest.raises(OmnigentError, match=r"\$SPEC_TOKEN.*'GITHUB_TOKEN'.*set but empty"):
        expand_env_vars({"GITHUB_TOKEN": "${SPEC_TOKEN}"})
    monkeypatch.setenv("SPEC_TOKEN", "value")
    assert expand_env_vars({"GITHUB_TOKEN": "Bearer $SPEC_TOKEN"}) == {
        "GITHUB_TOKEN": "Bearer value"
    }


@pytest.mark.parametrize("value", ["", "   \n"])
def test_a_secret_reference_resolving_to_blank_is_refused(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("SECRET_SOURCE", value)
    with pytest.raises(OmnigentError, match="'env:SECRET_SOURCE' is set but empty"):
        resolve_secret("env:SECRET_SOURCE")
    with pytest.raises(OmnigentError, match="set but empty"):
        resolve_secret("$SECRET_SOURCE")


def test_require_secret_value_keeps_a_value_and_never_echoes_it() -> None:
    assert require_secret_value("keychain:service", "value") == "value"
    with pytest.raises(OmnigentError) as caught:
        require_secret_value("keychain:service", " ")
    assert "keychain:service" in caught.value.message


def test_a_global_api_key_expanding_to_empty_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / "config.yaml").write_text(
        yaml.safe_dump({"auth": {"type": "api_key", "api_key": "$GLOBAL_KEY"}})
    )
    monkeypatch.setenv("GLOBAL_KEY", "")
    with pytest.raises(OmnigentError, match=r"auth\.api_key"):
        _load_global_auth()
    with pytest.raises(OmnigentError, match=r"auth\.api_key"):
        _build_openai_agents_sdk_spawn_env(_spec("openai-agents-sdk"))


@pytest.mark.parametrize("harness", sorted(_BUILDERS))
def test_an_empty_spec_api_key_is_refused(harness: str) -> None:
    build, _ = _BUILDERS[harness]
    with pytest.raises(OmnigentError, match=r"executor\.auth\.api_key"):
        build(_spec(harness, ApiKeyAuth(api_key=" ")))


def test_an_empty_openai_agents_spec_api_key_is_refused() -> None:
    with pytest.raises(OmnigentError, match=r"executor\.auth\.api_key"):
        _build_openai_agents_sdk_spawn_env(_spec("openai-agents-sdk", ApiKeyAuth(api_key=" ")))


@pytest.mark.parametrize("contents", [None, "invalid-secret-data", "[]", '{"stored-key": 42}'])
@pytest.mark.parametrize(
    ("harness", "ref_field"), [("cursor", "api_key_ref"), ("copilot", "github_token_ref")]
)
def test_unreadable_setup_file_blocks_inherited_key(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    contents: str | None,
    harness: str,
    ref_field: str,
) -> None:
    (tmp_path / "config.yaml").write_text(
        yaml.safe_dump({harness: {ref_field: "keychain:stored-key"}})
    )
    if contents is not None:
        (tmp_path / "secrets.json").write_text(contents)
    monkeypatch.setenv(_AMBIENT[harness], "inherited-key")
    build, _ = _BUILDERS[harness]
    with pytest.raises(OmnigentError, match=r"Check the OS keyring or secrets\.json") as caught:
        build(_spec(harness))
    assert "invalid-secret-data" not in caught.value.message


@pytest.mark.parametrize("harness", sorted(_BUILDERS))
@pytest.mark.parametrize("stored_value", [None, ""])
def test_an_unreadable_stored_key_blocks_instead_of_using_the_inherited_one(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, harness: str, stored_value: str | None
) -> None:
    build, variable = _BUILDERS[harness]
    (tmp_path / "config.yaml").write_text(yaml.safe_dump(_STORED_BLOCK[harness]))
    if stored_value is not None:
        monkeypatch.setenv("STORED_KEY_SOURCE", stored_value)
    monkeypatch.setenv(_AMBIENT[harness], "inherited-key")

    # Off, the spawn keeps upstream's fallback to the inherited key.
    assert build(_spec(harness))[variable] == "inherited-key"

    monkeypatch.setenv("OMNIGENT_FEATURES", "credentials_fail_closed")
    with pytest.raises(OmnigentError, match=f"The {harness} key stored in config.yaml"):
        build(_spec(harness))


@pytest.mark.parametrize("harness", sorted(_BUILDERS))
def test_a_readable_stored_key_or_none_at_all_still_spawns(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, harness: str
) -> None:
    build, variable = _BUILDERS[harness]
    monkeypatch.setenv("OMNIGENT_FEATURES", "credentials_fail_closed")
    monkeypatch.setenv(_AMBIENT[harness], "inherited-key")
    # Nothing stored: the inherited key is the user's choice.
    assert build(_spec(harness))[variable] == "inherited-key"

    (tmp_path / "config.yaml").write_text(yaml.safe_dump(_STORED_BLOCK[harness]))
    monkeypatch.setenv("STORED_KEY_SOURCE", "stored-key")
    assert build(_spec(harness))[variable] == "stored-key"


@pytest.mark.parametrize(
    ("harness", "model"),
    [
        ("antigravity", "model-a"),
        ("copilot", "model-a"),
        # Without a stored token this model would move the session to the Databricks gateway.
        ("copilot", "databricks-test-model"),
        ("cursor", "model-a"),
    ],
)
def test_a_stored_key_deleted_after_the_check_is_still_the_one_used(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, harness: str, model: str
) -> None:
    build, variable = _BUILDERS[harness]
    ((ref_field, _),) = _STORED_BLOCK[harness][harness].items()
    (tmp_path / "config.yaml").write_text(
        yaml.safe_dump({harness: {ref_field: "keychain:stored-key"}})
    )
    monkeypatch.setenv(_AMBIENT[harness], "inherited-key")
    secrets_file = tmp_path / "secrets.json"
    secrets_file.write_text('{"stored-key": "checked-key"}')
    check = strict_secrets.require_harness_key

    def check_then_delete(*args: Any) -> Any:
        checked = check(*args)
        secrets_file.unlink()
        return checked

    monkeypatch.setattr(strict_secrets, "require_harness_key", check_then_delete)
    spec = _spec(harness)
    spec.executor.model = spec.llm.model = model
    env = build(spec)
    assert env[variable] == "checked-key"
    assert not env.get("HARNESS_COPILOT_GATEWAY")
    # The key stays out of the spec, which later spawns share.
    assert spec.executor.auth is None


@pytest.mark.parametrize("backend", ["github", "databricks"])
def test_copilot_checks_the_stored_token_only_on_the_github_route(
    tmp_path: Path, backend: str
) -> None:
    (tmp_path / "config.yaml").write_text(
        yaml.safe_dump(
            {
                "providers": {"gateway": {"kind": "databricks", "profile": "test-profile"}},
                "copilot": {
                    "backend": backend,
                    "databricks_provider": "gateway",
                    "github_token_ref": "keychain:copilot",
                },
            }
        )
    )
    spec = _spec("copilot")
    spec.executor.model = spec.llm.model = "databricks-test-model"
    if backend == "github":
        with pytest.raises(OmnigentError, match=r"The copilot key stored in config\.yaml"):
            _build_copilot_spawn_env(spec)
    else:
        env = _build_copilot_spawn_env(spec)
        assert env["HARNESS_COPILOT_GATEWAY"] == "true"
        assert "HARNESS_COPILOT_GITHUB_TOKEN" not in env


_ENDPOINT = {"base_url": "https://gateway.example.com", "api_key": "made-up-key"}


@pytest.mark.parametrize(
    ("selected", "entry", "expected"),
    [
        ({"backend": "provider", "provider": "team"}, None, ["'team'", "not configured"]),
        ({"backend": "provider"}, None, ["names no provider"]),
        (
            {"backend": "provider", "provider": "team"},
            {"kind": "subscription", "cli": "claude"},
            ["'team'", "is a subscription provider"],
        ),
        (
            {"backend": "provider", "provider": "team"},
            {"kind": "key", "gemini": _ENDPOINT},
            ["'team'", "anthropic or openai endpoint"],
        ),
        (
            {"backend": "provider", "provider": "team"},
            {"kind": "key", "openai": {"api_key": "made-up-key"}},
            ["'team'", "base_url is required"],
        ),
    ],
)
def test_an_unusable_selected_copilot_provider_is_named_instead_of_the_stored_key(
    tmp_path: Path, selected: dict[str, str], entry: dict[str, Any] | None, expected: list[str]
) -> None:
    config = {
        "providers": {"team": entry} if entry else {},
        "copilot": {**selected, "github_token_ref": "keychain:copilot"},
    }
    (tmp_path / "config.yaml").write_text(yaml.safe_dump(config))
    spec = _spec("copilot")
    spec.executor.model = spec.llm.model = "databricks-test-model"
    with pytest.raises(OmnigentError) as refused:
        _build_copilot_spawn_env(spec)
    assert all(part in refused.value.message for part in expected), refused.value.message
    assert "copilot key" not in refused.value.message
    assert "made-up-key" not in refused.value.message


def test_unreadable_inline_stored_key_is_not_echoed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    literal = "private-value$STORED_KEY_SOURCE"
    (tmp_path / "config.yaml").write_text(yaml.safe_dump({"cursor": {"api_key_ref": literal}}))
    monkeypatch.setenv("OMNIGENT_FEATURES", "credentials_fail_closed")
    with pytest.raises(OmnigentError, match=r"Check the OS keyring or secrets\.json") as caught:
        _build_cursor_spawn_env(_spec("cursor"))
    assert literal not in caught.value.message
