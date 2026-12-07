"""The models a project connection offers, and the picker rows that follow."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from omnigent.project_connection_models import (
    declared_models,
    project_model_options,
    project_model_options_for_session,
    restrict_model_options,
)
from omnigent.project_connections import ProjectConnectionError, parse_connection

ROWS = [
    {"id": "opus", "model": "claude-opus-x", "displayName": "Opus"},
    {"id": "sonnet", "model": "claude-sonnet-x", "displayName": "Sonnet"},
    {"id": "haiku", "model": "claude-haiku-x", "displayName": "Haiku"},
]


def test_connection_models_list_is_validated_and_deduplicated() -> None:
    connection = parse_connection("codex", {"codex_profile": "team", "models": ["a", "b", "a"]})
    assert connection.models == ("a", "b")
    assert connection.as_config()["models"] == ["a", "b"]


@pytest.mark.parametrize("models", ["a", [""], [3], ["x" * 201], ["a\nb"]])
def test_connection_models_list_rejects_malformed_values(models: object) -> None:
    with pytest.raises(ProjectConnectionError):
        parse_connection("codex", {"codex_profile": "team", "models": models})


def test_codex_profile_model_is_read_from_config_toml(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "config.toml").write_text(
        'model = "ambient"\n[profiles.team]\nmodel = "gw-model"\n', encoding="utf-8"
    )
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    assert declared_models(parse_connection("codex", {"codex_profile": "team"})) == ["gw-model"]
    assert declared_models(parse_connection("codex", {"codex_profile": "other"})) == []


def test_claude_settings_model_and_tier_env_are_read_default_first(tmp_path: Path) -> None:
    settings = tmp_path / "s.json"
    settings.write_text(
        json.dumps(
            {
                "model": "main",
                "env": {"ANTHROPIC_DEFAULT_HAIKU_MODEL": "small", "ANTHROPIC_MODEL": "main"},
            }
        ),
        encoding="utf-8",
    )
    connection = parse_connection("claude", {"claude_settings": str(settings)})
    assert declared_models(connection) == ["main", "small"]


def test_unreadable_settings_declare_nothing(tmp_path: Path) -> None:
    connection = parse_connection("claude", {"claude_settings": str(tmp_path / "missing.json")})
    assert declared_models(connection) == []


def test_explicit_models_win_over_the_profile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "config.toml").write_text('[profiles.team]\nmodel = "gw"\n', encoding="utf-8")
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    connection = parse_connection("codex", {"codex_profile": "team", "models": ["x", "y"]})
    assert declared_models(connection) == ["x", "y"]


def test_restrict_keeps_declared_rows_default_first_and_adds_unknown_models() -> None:
    rows = restrict_model_options(ROWS, ["claude-sonnet-x", "gateway-only", "opus"])
    assert [row["id"] for row in rows] == ["sonnet", "gateway-only", "opus"]
    assert rows[1] == {"id": "gateway-only", "displayName": "gateway-only"}


def test_restrict_without_declared_models_keeps_the_catalog() -> None:
    assert restrict_model_options(ROWS, []) == ROWS


def test_project_without_a_connection_for_the_family_is_unchanged() -> None:
    config = {"connections": {"codex": {"codex_profile": "t", "models": ["m"]}}}
    assert project_model_options(ROWS, project_config=config, family="claude") == ROWS
    assert project_model_options(ROWS, project_config=None, family="claude") == ROWS
    assert project_model_options(ROWS, project_config=config, family=None) == ROWS


def test_malformed_connections_leave_the_catalog_alone() -> None:
    assert project_model_options(ROWS, project_config={"connections": 3}, family="claude") == ROWS


class _Store:
    def __init__(self, config: dict[str, object] | None) -> None:
        self._config = config

    def get(self, project_id: str, *, user_id: str | None) -> SimpleNamespace | None:
        if self._config is None or user_id != "owner":
            return None
        return SimpleNamespace(config=self._config)


def test_session_options_follow_the_project_connection() -> None:
    store = _Store({"connections": {"claude": {"claude_settings": "x.json", "models": ["haiku"]}}})
    args = {"project_id": "p", "harness": "claude-native", "options": ROWS}
    assert project_model_options_for_session(store, user_id="owner", **args) == [ROWS[2]]
    # Not the owner, no project, or no store: the harness catalog.
    assert project_model_options_for_session(store, user_id="other", **args) == ROWS
    assert project_model_options_for_session(None, user_id="owner", **args) == ROWS
    no_project = {**args, "project_id": None}
    assert project_model_options_for_session(store, user_id="owner", **no_project) == ROWS
