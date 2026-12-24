"""The models a project connection offers, and the picker rows that follow."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

import pytest
from fastapi import Request

from omnigent.project_connection_models import (
    NO_CONNECTION_MODELS,
    declared_models,
    narrow_model_options_for_project,
    project_model_options,
    project_model_options_for_session,
    restrict_model_options,
    snapshot_model_options,
    with_project_models,
)
from omnigent.project_connections import ProjectConnectionError, parse_connection
from omnigent.server.auth import LEVEL_OWNER
from omnigent.server.feature_flags import resolve_feature_flags

if TYPE_CHECKING:
    from omnigent.entities import Conversation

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


def test_connection_files_are_never_opened_on_the_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A profile or settings file names a file on the host; the server lists only
    # the connection's own models and keeps the catalog otherwise.
    (tmp_path / "config.toml").write_text('[profiles.team]\nmodel = "gw"\n', encoding="utf-8")
    settings = tmp_path / "s.json"
    settings.write_text(json.dumps({"model": "main"}), encoding="utf-8")
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))

    def refuse(*_args: object, **_kwargs: object) -> str:
        raise AssertionError("the server opened a connection file")

    monkeypatch.setattr(Path, "read_text", refuse)
    assert declared_models(parse_connection("codex", {"codex_profile": "team"})) == []
    claude = parse_connection("claude", {"claude_settings": settings.as_posix()})
    assert declared_models(claude) == []
    assert (
        project_model_options(
            ROWS, project_config={"connections": {"claude": claude.as_config()}}, family="claude"
        )
        == ROWS
    )


def test_explicit_models_are_the_declared_models() -> None:
    connection = parse_connection("codex", {"codex_profile": "team", "models": ["x", "y"]})
    assert declared_models(connection) == ["x", "y"]


def test_restrict_keeps_declared_rows_default_first_and_adds_unknown_models() -> None:
    rows = restrict_model_options(ROWS, ["claude-sonnet-x", "gateway-only", "opus"])
    assert [row["id"] for row in rows] == ["sonnet", "gateway-only", "opus"]
    assert rows[1] == {"id": "gateway-only", "displayName": "gateway-only", "isDefault": False}
    # The default comes first and is the row the picker preselects.
    assert [row["isDefault"] for row in rows] == [True, False, False]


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
    store = _Store(
        {"connections": {"claude": {"claude_settings": "/x.json", "models": ["haiku"]}}}
    )
    args = {"project_id": "p", "harness": "claude-native", "options": ROWS}
    assert project_model_options_for_session(store, user_id="owner", **args) == [
        {**ROWS[2], "isDefault": True}
    ]
    # Not the owner, no project, or no store: the harness catalog.
    assert project_model_options_for_session(store, user_id="other", **args) == ROWS
    assert project_model_options_for_session(None, user_id="owner", **args) == ROWS
    no_project = {**args, "project_id": None}
    assert project_model_options_for_session(store, user_id="owner", **no_project) == ROWS


async def test_session_options_use_the_session_owners_project() -> None:
    # A collaborator viewing the session sees the owner's project models.
    state = SimpleNamespace(
        feature_flags=resolve_feature_flags({"OMNIGENT_FEATURES": "project_connections"}),
        project_store=_Store(
            {"connections": {"codex": {"codex_profile": "t", "models": ["haiku"]}}}
        ),
        permission_store=SimpleNamespace(
            list_for_session=lambda _id, limit: (
                [
                    SimpleNamespace(user_id="viewer", level=1),
                    SimpleNamespace(user_id="owner", level=LEVEL_OWNER),
                ],
                None,
            )
        ),
    )
    request = cast(Request, SimpleNamespace(app=SimpleNamespace(state=state)))
    conv = cast("Conversation", SimpleNamespace(id="s", project_id="p"))
    rows = await narrow_model_options_for_project(request, conv, "viewer", "codex-native", ROWS)
    assert rows == [{**ROWS[2], "isDefault": True}]


@pytest.mark.parametrize(
    ("with_request", "enforce", "models", "expected"),
    [
        (False, True, [], (ROWS, None)),
        (True, True, ["haiku"], ([{**ROWS[2], "isDefault": True}], None)),
        (True, True, [], ([], NO_CONNECTION_MODELS)),
        # Not enforced: the host's own access stays allowed, and so does its catalog.
        (True, False, [], (ROWS, None)),
    ],
    ids=["no-request", "connection-models", "connection-without-models", "not-enforced"],
)
async def test_a_snapshot_says_why_a_connection_left_no_models(
    with_request: bool,
    enforce: bool,
    models: list[str],
    expected: tuple[list[dict[str, str]], str | None],
) -> None:
    binding = {"source": "managed", "connection_id": "a" * 32, "enforce": enforce}
    offered = [{"id": model, "harnesses": ["codex"]} for model in models]
    state = SimpleNamespace(
        feature_flags=resolve_feature_flags({"OMNIGENT_FEATURES": "project_connections"}),
        project_store=_Store({"connections": {"codex": binding}}),
        managed_connections_store=SimpleNamespace(
            get=lambda _id, user_id: SimpleNamespace(effective_models=lambda: offered)
        ),
    )
    request = cast(Request, SimpleNamespace(app=SimpleNamespace(state=state)))
    conv = cast("Conversation", SimpleNamespace(id="s", project_id="p"))
    answer = await snapshot_model_options(
        request if with_request else None, conv, "owner", "codex-native", ROWS
    )
    assert answer == expected


@pytest.mark.parametrize(
    ("features", "project_id", "user_id", "expected"),
    [
        ("project_connections", "p", "owner", [{**ROWS[2], "isDefault": True}]),
        ("project_connections", "p", "other", ROWS),
        ("project_connections", None, "owner", ROWS),
        ("", "p", "owner", ROWS),
    ],
    ids=["own-project", "not-the-owner", "no-project", "feature-off"],
)
async def test_a_host_listing_follows_the_new_sessions_project(
    features: str, project_id: str | None, user_id: str, expected: list[dict[str, str]]
) -> None:
    state = SimpleNamespace(
        feature_flags=resolve_feature_flags({"OMNIGENT_FEATURES": features}),
        project_store=_Store(
            {"connections": {"codex": {"codex_profile": "t", "models": ["haiku"]}}}
        ),
    )
    request = cast(Request, SimpleNamespace(app=SimpleNamespace(state=state)))
    listing = SimpleNamespace(models=list(ROWS))

    answered = await with_project_models(request, listing, project_id, user_id, "codex-native")

    assert answered is listing
    assert answered.models == expected
