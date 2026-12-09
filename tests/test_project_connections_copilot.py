"""Copilot as a project connection family: managed connections only, as a BYOK provider."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from omnigent.managed_connections import ManagedConnectionError, _validate_harnesses
from omnigent.project_connection_models import managed_model_ids, project_model_options
from omnigent.project_connections import (
    ProjectConnectionError,
    apply_connection_to_launch_args,
    harness_family,
    parse_connection,
    routed_family,
    routing_label,
    split_routing_label,
    with_connection,
)

CID = "0123456789abcdef0123456789abcdef"
MANAGED = {"source": "managed", "connection_id": CID}
CONFIG = {"connections": {"copilot": MANAGED}}


@pytest.mark.parametrize(
    ("harness", "family"),
    [("copilot", "copilot"), ("acp:copilot-cli", "copilot"), ("acp:other", None), ("acp", None)],
)
def test_copilot_harnesses_belong_to_the_copilot_family(harness: str, family: str | None) -> None:
    assert harness_family(harness) == family


def test_a_copilot_connection_binds_a_managed_connection() -> None:
    connection = parse_connection("copilot", MANAGED)
    assert connection.family == "copilot"
    assert connection.connection_id == CID
    assert with_connection({}, "copilot", MANAGED)["connections"]["copilot"]["source"] == "managed"


@pytest.mark.parametrize(
    "raw",
    [
        {},
        {"source": "harness-native"},
        {"codex_profile": "team-a"},
        {"claude_settings": "/s.json"},
    ],
)
def test_a_copilot_connection_without_a_managed_source_is_refused(raw: dict[str, str]) -> None:
    with pytest.raises(ProjectConnectionError, match="must be a managed connection"):
        parse_connection("copilot", raw)


def test_an_unknown_family_lists_copilot() -> None:
    with pytest.raises(ProjectConnectionError, match="claude, codex or copilot"):
        parse_connection("gemini", MANAGED)


def test_a_managed_connection_may_allow_copilot() -> None:
    assert _validate_harnesses(["copilot"]) == ("copilot",)
    assert "copilot" in _validate_harnesses(None)
    with pytest.raises(ManagedConnectionError):
        _validate_harnesses(["copilot-cli"])


@pytest.mark.parametrize("harness", ["copilot", "acp:copilot-cli"])
def test_a_copilot_session_is_routed_through_the_managed_connection(harness: str) -> None:
    # Enforced and applicable: no refusal, no launch flag, and the session is labelled.
    args = apply_connection_to_launch_args(
        project_config=CONFIG, harness=harness, executor_auth=None, launch_args=None
    )
    assert args is None
    family = routed_family(
        project_config=CONFIG, harness=harness, executor_auth=None, launch_args=args
    )
    assert family == "copilot"
    assert split_routing_label(routing_label(family, isolate_config=True)) == ("copilot", True)


def test_an_explicit_agent_auth_wins_over_the_copilot_connection() -> None:
    assert (
        routed_family(
            project_config=CONFIG, harness="copilot", executor_auth=object(), launch_args=None
        )
        is None
    )


def test_a_copilot_connection_does_not_route_other_harnesses() -> None:
    for harness in ("claude-native", "codex", "acp:other"):
        assert (
            routed_family(
                project_config=CONFIG, harness=harness, executor_auth=None, launch_args=None
            )
            is None
        )


class _Service:
    """A managed-connection service holding one connection for one owner."""

    def __init__(self, models: list[dict[str, object]]) -> None:
        self.models = tuple(models)

    def get(self, connection_id: str, *, user_id: str | None) -> SimpleNamespace | None:
        if connection_id != CID or user_id != "alice":
            return None
        return SimpleNamespace(models=self.models)

    def ensure_auto_models(
        self, connection_id: str, *, user_id: str | None
    ) -> SimpleNamespace | None:
        return self.get(connection_id, user_id=user_id)


def test_managed_model_ids_put_the_default_first() -> None:
    service = _Service([{"id": "small"}, {"id": "large", "default": True}])
    assert managed_model_ids(service, CID, user_id="alice", family="copilot") == ["large", "small"]
    assert managed_model_ids(service, CID, user_id="bob", family="copilot") == []
    assert managed_model_ids(None, CID, user_id="alice", family="copilot") == []


def test_the_picker_of_a_bound_copilot_session_lists_the_connection_models() -> None:
    catalog = [{"id": "auto", "displayName": "Auto"}, {"id": "small", "displayName": "Small"}]
    service = _Service([{"id": "small"}, {"id": "gateway-model", "default": True}])
    rows = project_model_options(
        catalog,
        project_config=CONFIG,
        family="copilot",
        managed_connections=service,
        user_id="alice",
    )
    assert rows == [
        {"id": "gateway-model", "displayName": "gateway-model", "isDefault": True},
        {"id": "small", "displayName": "Small", "isDefault": False},
    ]
    # An unbound session keeps the harness catalog.
    assert project_model_options(catalog, project_config={}, family="copilot") == catalog
