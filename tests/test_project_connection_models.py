"""The models a project connection offers, and the picker rows that follow."""

from __future__ import annotations

from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

import pytest
from fastapi import Request

from omnigent.project_connection_models import (
    NO_CONNECTION_MODELS,
    narrow_model_options_for_project,
    project_model_options,
    project_model_options_for_session,
    restrict_model_options,
    snapshot_model_options,
    with_project_models,
    wrap_build_session_response,
)
from omnigent.server.auth import LEVEL_OWNER
from tests._helpers.managed_route import routed_labels

if TYPE_CHECKING:
    from omnigent.entities import Conversation

ROWS = [
    {"id": "opus", "model": "claude-opus-x", "displayName": "Opus"},
    {"id": "sonnet", "model": "claude-sonnet-x", "displayName": "Sonnet"},
    {"id": "haiku", "model": "claude-haiku-x", "displayName": "Haiku"},
]


CID = "a" * 32


def _binding(**extra: object) -> dict[str, object]:
    return {"source": "managed", "connection_id": CID, **extra}


def _session(labels: dict[str, str]) -> Conversation:
    return cast("Conversation", SimpleNamespace(id="s", project_id="p", labels=labels))


def _connections(*models: str) -> SimpleNamespace:
    """The managed connections store: every connection offers each harness *models*."""
    offered = [
        {"id": model, "harnesses": ["claude", "codex", "copilot"], "default": model == models[0]}
        for model in models
    ]
    return SimpleNamespace(
        get=lambda _id, user_id: SimpleNamespace(effective_models=lambda: offered)
    )


@pytest.mark.parametrize("enforce", [True, False])
def test_a_stored_host_binding_keeps_the_harness_catalog(enforce: bool) -> None:
    binding = {"codex_profile": "team", "models": ["haiku"], "enforce": enforce}
    assert (
        project_model_options(
            ROWS,
            project_config={"connections": {"codex": binding}},
            family="codex",
            managed_connections=_connections("haiku"),
        )
        == ROWS
    )


def test_restrict_keeps_declared_rows_default_first_and_adds_unknown_models() -> None:
    rows = restrict_model_options(ROWS, ["claude-sonnet-x", "gateway-only", "opus"])
    assert [row["id"] for row in rows] == ["sonnet", "gateway-only", "opus"]
    assert rows[1] == {"id": "gateway-only", "displayName": "gateway-only", "isDefault": False}
    # The default comes first and is the row the picker preselects.
    assert [row["isDefault"] for row in rows] == [True, False, False]


def test_restrict_without_declared_models_keeps_the_catalog() -> None:
    assert restrict_model_options(ROWS, []) == ROWS


def test_project_without_a_connection_for_the_family_is_unchanged() -> None:
    config = {"connections": {"codex": _binding()}}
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


@pytest.mark.parametrize(
    ("family", "harness"), [("claude", "claude-native"), ("copilot", "copilot-native")]
)
def test_session_options_follow_the_project_connection(family: str, harness: str) -> None:
    store = _Store({"connections": {family: _binding()}})
    args = {
        "project_id": "p",
        "harness": harness,
        "options": ROWS,
        "managed_connections": _connections("haiku"),
    }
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
        project_store=_Store({"connections": {"codex": _binding()}}),
        managed_connections_store=_connections("haiku"),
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
    conv = _session(routed_labels("codex+isolated", CID))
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
        project_store=_Store({"connections": {"codex": binding}}),
        managed_connections_store=SimpleNamespace(
            get=lambda _id, user_id: SimpleNamespace(effective_models=lambda: offered)
        ),
    )
    request = cast(Request, SimpleNamespace(app=SimpleNamespace(state=state)))
    conv = _session(routed_labels("codex+isolated", CID))
    answer = await snapshot_model_options(
        request if with_request else None, conv, "owner", "codex-native", ROWS
    )
    assert answer == expected


@pytest.mark.parametrize("models", [[], ["haiku"]], ids=["no-models", "models"])
@pytest.mark.parametrize("harness", ["copilot", "copilot-native", "acp:copilot-cli"])
@pytest.mark.parametrize(
    "labels", [{}, routed_labels("claude+isolated", CID)], ids=["unrouted", "another-family"]
)
async def test_a_session_on_the_persons_own_account_keeps_the_accounts_models(
    labels: dict[str, str], harness: str, models: list[str]
) -> None:
    """Its project's connection is optional, and the session does not use it."""
    state = SimpleNamespace(
        project_store=_Store({"connections": {"copilot": _binding()}}),
        managed_connections_store=_connections(*models),
    )
    request = cast(Request, SimpleNamespace(app=SimpleNamespace(state=state)))
    rows = [{"id": "auto", "isDefault": True}, *ROWS]

    async def answer(session_labels: dict[str, str]) -> tuple[list[dict[str, object]], str | None]:
        return await snapshot_model_options(
            request, _session(session_labels), "owner", harness, rows
        )

    assert await answer(labels) == (rows, None)
    # The counterpart on the connection.
    offered, _ = await answer(routed_labels("copilot+isolated", CID))
    assert [row["id"] for row in offered] == models


@pytest.mark.parametrize("family", ["claude", "codex", "copilot"])
@pytest.mark.parametrize(
    ("picked", "offered", "shown"),
    [
        # The connection has the model from another provider only, and that one runs.
        ("azure:gpt-6-luna", ["openai:gpt-6-luna"], "openai:gpt-6-luna"),
        ("azure:gpt-6-luna", ["openai:gpt-6-luna", "azure:gpt-6-luna"], "azure:gpt-6-luna"),
        # A name that no entry matches is sent as it is, and an alias names no provider.
        ("azure:gpt-6-luna", ["openai:gpt-6-astra"], "azure:gpt-6-luna"),
        ("azure:gpt-6-luna", [], "azure:gpt-6-luna"),
        ("azure:claude-x[1m]", ["anthropic:claude-x"], "anthropic:claude-x[1m]"),
        ("opus", ["anthropic:claude-opus-5-5"], "opus"),
        (None, ["openai:gpt-6-luna"], None),
    ],
)
def test_a_session_shows_the_model_that_its_connection_runs(
    family: str, picked: str | None, offered: list[str], shown: str | None
) -> None:
    rows = [SimpleNamespace(id=model, isDefault=not n) for n, model in enumerate(offered)]

    def answer(labels: dict[str, str]) -> tuple[str | None, str | None]:
        response = SimpleNamespace(
            labels=labels, model_options=rows, model_override=picked, llm_model=picked
        )
        wrap_build_session_response(lambda: response)()
        return response.model_override, response.llm_model

    assert answer(routed_labels(f"{family}+isolated", CID)) == (shown, shown)
    # On the person's own account, nothing but the pick is known.
    assert answer({}) == (picked, picked)


@pytest.mark.parametrize("enforce", [True, False])
def test_copilot_on_a_connection_without_models_is_not_offered_the_accounts(enforce: bool) -> None:
    connections = SimpleNamespace(get=lambda _id, user_id: SimpleNamespace(effective_models=list))
    options = project_model_options(
        [{"id": "auto", "isDefault": True}, *ROWS],
        project_config={"connections": {"copilot": _binding(enforce=enforce)}},
        family="copilot",
        managed_connections=connections,
    )
    assert options == []


@pytest.mark.parametrize(
    ("project_id", "user_id", "expected"),
    [
        ("p", "owner", [{**ROWS[2], "isDefault": True}]),
        ("p", "other", ROWS),
        (None, "owner", ROWS),
    ],
    ids=["own-project", "not-the-owner", "no-project"],
)
async def test_a_host_listing_follows_the_new_sessions_project(
    project_id: str | None, user_id: str, expected: list[dict[str, str]]
) -> None:
    state = SimpleNamespace(
        project_store=_Store({"connections": {"codex": _binding()}}),
        managed_connections_store=_connections("haiku"),
    )
    request = cast(Request, SimpleNamespace(app=SimpleNamespace(state=state)))
    listing = SimpleNamespace(models=list(ROWS))

    answered = await with_project_models(request, listing, project_id, user_id, "codex-native")

    assert answered is listing
    assert answered.models == expected
