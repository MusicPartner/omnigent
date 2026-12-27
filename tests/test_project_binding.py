"""A project change on an existing session and its model connection."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from omnigent.project_binding import (
    PROJECT_CONNECTION_NOTE_LABEL_KEY,
    ConnectionRebind,
    rebind_connection,
    rebind_session_project,
)
from omnigent.project_connections import (
    MANAGED_CONNECTION_LABEL_KEY,
    PROJECT_CONNECTION_LABEL_KEY,
)

MANAGED_A = "a" * 32
MANAGED_B = "b" * 32


def _managed(connection_id: str) -> dict[str, object]:
    return {"connections": {"claude": {"source": "managed", "connection_id": connection_id}}}


HOST_CLAUDE = {"connections": {"claude": {"claude_settings": "/team.json"}}}


def test_a_session_on_a_managed_connection_keeps_it_when_the_project_binds_none() -> None:
    result = rebind_connection(
        routing_label_value="claude+isolated",
        new_config=HOST_CLAUDE,
        managed_label_value=MANAGED_A,
    )
    assert result.managed_connection_id is None
    assert "needs a Claude connection, and the new project has none" in (result.note or "")


@pytest.mark.parametrize("new_config", [None, {"workspace": "/w"}, HOST_CLAUDE, "managed"])
def test_a_session_on_the_hosts_configuration_says_that_it_cannot_start_again(
    new_config: object,
) -> None:
    result = rebind_connection(
        routing_label_value="claude+isolated",
        new_config=_managed(MANAGED_B) if new_config == "managed" else new_config,
    )
    assert result.managed_connection_id is None
    assert "harness configuration" in (result.note or "")
    assert "can't start again" in (result.note or "")
    assert "start a new session" in (result.note or "")


@pytest.mark.parametrize(
    ("new_config", "noted"),
    [(None, False), ({"workspace": "/w"}, False), (HOST_CLAUDE, False), ("managed", True)],
)
def test_an_unrouted_session_is_not_routed_by_a_move(new_config: object, noted: bool) -> None:
    result = rebind_connection(
        routing_label_value=None,
        new_config=_managed(MANAGED_B) if new_config == "managed" else new_config,
    )
    assert result.managed_connection_id is None
    assert ("keeps its own sign-in" in (result.note or "")) is noted


def test_managed_to_another_managed_connection_moves_the_label() -> None:
    result = rebind_connection(
        routing_label_value="claude+isolated",
        new_config=_managed(MANAGED_B),
        managed_label_value=MANAGED_A,
    )
    assert result == ConnectionRebind(managed_connection_id=MANAGED_B)


def test_same_managed_connection_changes_nothing() -> None:
    result = rebind_connection(
        routing_label_value="claude+isolated",
        new_config=_managed(MANAGED_A),
        managed_label_value=MANAGED_A,
    )
    assert result == ConnectionRebind()


class _Conversations:
    def __init__(self, labels: dict[str, str]) -> None:
        self.session = SimpleNamespace(labels=labels)
        self.set: dict[str, str] = {}
        self.deleted: list[str] = []

    def get_conversation(self, _id: str) -> SimpleNamespace:
        return self.session

    def set_labels(self, _id: str, labels: dict[str, str]) -> None:
        self.set.update(labels)

    def delete_label(self, _id: str, key: str) -> None:
        self.deleted.append(key)


class _Projects:
    def __init__(self, configs: dict[str, dict[str, object]]) -> None:
        self._configs = configs

    def get(self, project_id: str, *, user_id: str | None) -> SimpleNamespace | None:
        config = self._configs.get(project_id)
        return SimpleNamespace(config=config) if config is not None else None


def _move(store: _Conversations, new_config: dict[str, object]) -> None:
    rebind_session_project(
        store, _Projects({"b": new_config}), session_id="s", user_id="u", new_project_id="b"
    )


def test_session_move_records_why_it_kept_its_connection_and_clears_an_old_note() -> None:
    labels = {
        PROJECT_CONNECTION_LABEL_KEY: "claude+isolated",
        MANAGED_CONNECTION_LABEL_KEY: MANAGED_A,
        PROJECT_CONNECTION_NOTE_LABEL_KEY: "x",
    }
    store = _Conversations(labels)
    _move(store, _managed(MANAGED_A))
    assert store.deleted == [PROJECT_CONNECTION_NOTE_LABEL_KEY] and store.set == {}

    store = _Conversations(labels)
    _move(store, {})
    assert "can't start again" in store.set[PROJECT_CONNECTION_NOTE_LABEL_KEY]


def test_session_move_between_managed_connections_relabels_the_session() -> None:
    labels = {
        PROJECT_CONNECTION_LABEL_KEY: "claude+isolated",
        MANAGED_CONNECTION_LABEL_KEY: MANAGED_A,
    }
    store = _Conversations(labels)
    _move(store, _managed(MANAGED_B))
    assert store.set == {MANAGED_CONNECTION_LABEL_KEY: MANAGED_B}


def test_a_managed_session_leaving_its_project_says_that_it_cannot_start_again() -> None:
    for new_config in (None, {"workspace": "/w"}):
        result = rebind_connection(
            routing_label_value="claude+isolated",
            managed_label_value=MANAGED_A,
            new_config=new_config,
        )
        assert result.managed_connection_id is None
        assert "can't start again. Choose one in the project's settings" in (result.note or "")
