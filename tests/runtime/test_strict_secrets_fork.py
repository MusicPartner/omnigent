"""A configured credential that is empty or unreadable blocks the spawn."""

from __future__ import annotations

import traceback
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnigent.errors import OmnigentError
from omnigent.onboarding.provider_config import resolve_secret
from omnigent.runtime import strict_secrets
from omnigent.runtime.strict_secrets import empty_references, require_secret_value
from omnigent.runtime.workflow import (
    _build_copilot_spawn_env,
    _build_openai_agents_sdk_spawn_env,
    _load_global_auth,
)
from omnigent.spec.parser import expand_env_vars
from omnigent.spec.types import AgentSpec, ApiKeyAuth, ExecutorSpec, LLMConfig

_TOKEN = "HARNESS_COPILOT_GITHUB_TOKEN"


@pytest.fixture(autouse=True)
def _isolate(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("OMNIGENT_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("OMNIGENT_DISABLE_KEYRING", "1")
    monkeypatch.delenv("OMNIGENT_FEATURES", raising=False)
    monkeypatch.delenv("STORED_KEY_SOURCE", raising=False)
    for name in ("GH_TOKEN", "COPILOT_GITHUB_TOKEN", "GITHUB_TOKEN"):
        monkeypatch.delenv(name, raising=False)


def _store_ref(tmp_path: Path, ref: str) -> None:
    """Store *ref* as the Copilot key, as ``omnigent setup`` does."""
    (tmp_path / "config.yaml").write_text(yaml.safe_dump({"copilot": {"github_token_ref": ref}}))


def _spec(harness: str = "copilot", auth: ApiKeyAuth | None = None) -> AgentSpec:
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


@pytest.mark.parametrize(
    ("key", "value", "named"),
    [
        ("api_key", "$PRIV2", True),
        ("api_key", "${PRIV2}", True),
        ("api_key", "PRIV1$PRIV2", False),
        ("api_key", "PRIV1${PRIV2}", False),
        ("api_key", "$PRIV2/PRIV1", False),
        ("api_key", "$WHOLE_KEY", False),
        ("url", "${PRIV2}/mcp", True),
        ("url", "https://user:PRIV1$PRIV2@mcp.example.com/mcp", False),
        ("url", "https://${PRIV2}", True),
        ("url", "https://${PRIV2}/mcp", True),
        ("url", "https://${PRIV2}:PRIV1@mcp.example.com/mcp", False),
        ("url", "https://${PRIV2}:8080/mcp", True),
        ("url", "${PRIV2}:8080/mcp", True),
        ("host", "${PRIV2}:8080", True),
        ("host", "${PRIV2}:PRIV1", False),
        ("host", "PRIV1${PRIV2}:8080", False),
        ("host", "${PRIV2}:8080PRIV1", False),
        ("host", "${WHOLE_KEY}:8080", False),
        ("url", "https://${PRIV2}:8080@mcp.example.com/mcp", False),
        ("url", "https://${UNSET_HOST}:8080/PRIV1$PRIV2", False),
        ("url", "https://user:${PRIV2}@mcp.example.com/mcp", False),
        ("url", "https://mcp.example.com/${PRIV2}", False),
        ("url", "https://${UNSET_HOST}/PRIV1$PRIV2", False),
        ("Authorization", "Bearer ${PRIV2}", True),
        ("Authorization", "Bearer $PRIV2", False),
        ("Authorization", "Bearer PRIV1${PRIV2}", False),
        ("Authorization", "Bearer ${PRIV2}PRIV1", False),
        ("Authorization", "Bearer ${PRIV2}/PRIV1", False),
        ("Authorization", "Bearer ${WHOLE_KEY}", False),
    ],
)
def test_an_unresolved_spec_value_shows_no_part_of_a_key(
    monkeypatch: pytest.MonkeyPatch, key: str, value: str, named: bool
) -> None:
    """The runner and the server write this error, with its traceback, to their logs."""
    monkeypatch.setenv("WHOLE_KEY", "PRIV1$PRIV2")
    with pytest.raises(OmnigentError, match="Unresolved environment variable") as error:
        expand_env_vars({"model": "gpt", key: value})
    assert ("PRIV" in "".join(traceback.format_exception(error.value))) is named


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


def test_an_empty_spec_api_key_is_refused() -> None:
    with pytest.raises(OmnigentError, match=r"executor\.auth\.api_key"):
        _build_copilot_spawn_env(_spec(auth=ApiKeyAuth(api_key=" ")))


@pytest.mark.parametrize("contents", [None, "invalid-secret-data", "[]", '{"stored-key": 42}'])
def test_unreadable_setup_file_blocks_inherited_key(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, contents: str | None
) -> None:
    _store_ref(tmp_path, "keychain:stored-key")
    if contents is not None:
        (tmp_path / "secrets.json").write_text(contents)
    monkeypatch.setenv("GH_TOKEN", "inherited-key")
    with pytest.raises(OmnigentError, match=r"Check the OS keyring or secrets\.json") as caught:
        _build_copilot_spawn_env(_spec())
    assert "invalid-secret-data" not in caught.value.message


@pytest.mark.parametrize("stored_value", [None, ""])
def test_an_unreadable_stored_key_blocks_instead_of_using_the_inherited_one(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, stored_value: str | None
) -> None:
    _store_ref(tmp_path, "env:STORED_KEY_SOURCE")
    if stored_value is not None:
        monkeypatch.setenv("STORED_KEY_SOURCE", stored_value)
    monkeypatch.setenv("GH_TOKEN", "inherited-key")
    with pytest.raises(OmnigentError, match=r"The copilot key stored in config\.yaml"):
        _build_copilot_spawn_env(_spec())


def test_a_readable_stored_key_or_none_at_all_still_spawns(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("GH_TOKEN", "inherited-key")
    # Nothing stored: the inherited key is the user's choice.
    assert _build_copilot_spawn_env(_spec())[_TOKEN] == "inherited-key"

    _store_ref(tmp_path, "env:STORED_KEY_SOURCE")
    monkeypatch.setenv("STORED_KEY_SOURCE", "stored-key")
    assert _build_copilot_spawn_env(_spec())[_TOKEN] == "stored-key"


# Without a stored token the second model would move the session to the Databricks gateway.
@pytest.mark.parametrize("model", ["model-a", "databricks-test-model"])
def test_a_stored_key_deleted_after_the_check_is_still_the_one_used(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, model: str
) -> None:
    _store_ref(tmp_path, "keychain:stored-key")
    monkeypatch.setenv("GH_TOKEN", "inherited-key")
    secrets_file = tmp_path / "secrets.json"
    secrets_file.write_text('{"stored-key": "checked-key"}')
    check = strict_secrets.require_copilot_key

    def check_then_delete(*args: Any) -> Any:
        checked = check(*args)
        secrets_file.unlink()
        return checked

    monkeypatch.setattr(strict_secrets, "require_copilot_key", check_then_delete)
    spec = _spec()
    spec.executor.model = spec.llm.model = model
    env = _build_copilot_spawn_env(spec)
    assert env[_TOKEN] == "checked-key"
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
            ["'team'", "'providers:' in config.yaml is not valid"],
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
    _store_ref(tmp_path, literal)
    with pytest.raises(OmnigentError, match=r"cannot be resolved") as caught:
        _build_copilot_spawn_env(_spec())
    assert "private-value" not in caught.value.message
    assert "STORED_KEY_SOURCE" not in caught.value.message
