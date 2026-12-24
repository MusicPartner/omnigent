"""A project change on an existing session and its model connection."""

from __future__ import annotations

from types import SimpleNamespace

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


def _codex(profile: str, **extra: object) -> dict[str, object]:
    return {"connections": {"codex": {"codex_profile": profile, **extra}}}


ARGS = ["--model", "m", "--profile", "team-a"]


def test_compatible_connection_swaps_the_profile_for_the_next_start() -> None:
    result = rebind_connection(
        routing_label_value="codex+isolated",
        launch_args=ARGS,
        old_config=_codex("team-a"),
        new_config=_codex("team-b"),
    )
    assert result.launch_args == ["--model", "m", "--profile", "team-b"]
    assert result.note is None


def test_the_equals_form_of_the_selector_is_swapped_too() -> None:
    result = rebind_connection(
        routing_label_value="codex+isolated",
        launch_args=["--profile=team-a"],
        old_config=_codex("team-a"),
        new_config=_codex("team-b"),
    )
    assert result.launch_args == ["--profile=team-b"]


def test_same_connection_changes_nothing() -> None:
    result = rebind_connection(
        routing_label_value="codex+isolated",
        launch_args=ARGS,
        old_config=_codex("team-a"),
        new_config=_codex("team-a"),
    )
    assert result.launch_args is None and result.note is None


def test_project_without_a_connection_of_the_family_keeps_the_connection() -> None:
    other_family = {"connections": {"claude": {"claude_settings": "/s.json"}}}
    for new_config in (None, {"workspace": "/w"}, other_family):
        result = rebind_connection(
            routing_label_value="codex+isolated",
            launch_args=ARGS,
            old_config=_codex("team-a"),
            new_config=new_config,
        )
        assert result.launch_args is None
        assert "keeps its codex connection" in (result.note or "")


def test_different_isolation_keeps_the_connection() -> None:
    result = rebind_connection(
        routing_label_value="codex+isolated",
        launch_args=ARGS,
        old_config=_codex("team-a"),
        new_config=_codex("team-b", isolate_config=False),
    )
    assert result.launch_args is None
    assert "isolates its config directory differently" in (result.note or "")


def test_unrouted_session_is_not_routed_by_a_move() -> None:
    result = rebind_connection(
        routing_label_value=None,
        launch_args=["--model", "m"],
        old_config=None,
        new_config=_codex("team-b"),
    )
    assert result.launch_args is None
    assert "keeps its own credentials" in (result.note or "")
    quiet = rebind_connection(
        routing_label_value=None, launch_args=None, old_config=None, new_config={"workspace": "/w"}
    )
    assert quiet.launch_args is None and quiet.note is None


def test_launch_args_that_lost_the_selector_are_left_alone() -> None:
    result = rebind_connection(
        routing_label_value="codex+isolated",
        launch_args=["--model", "m"],
        old_config=_codex("team-a"),
        new_config=_codex("team-b"),
    )
    assert result.launch_args is None
    assert "no longer name its connection" in (result.note or "")


MANAGED_A = "a" * 32
MANAGED_B = "b" * 32


def _managed(connection_id: str) -> dict[str, object]:
    return {"connections": {"claude": {"source": "managed", "connection_id": connection_id}}}


def _claude_native(settings: str) -> dict[str, object]:
    return {"connections": {"claude": {"claude_settings": settings}}}


def test_managed_to_native_keeps_the_managed_connection_and_says_why() -> None:
    result = rebind_connection(
        routing_label_value="claude+isolated",
        launch_args=["--model", "m"],
        old_config=_managed(MANAGED_A),
        new_config=_claude_native("/team.json"),
        managed_label_value=MANAGED_A,
    )
    assert result.launch_args is None and result.managed_connection_id is None
    assert "does not bind" in (result.note or "")


def test_native_to_managed_keeps_the_settings_file_and_says_why() -> None:
    result = rebind_connection(
        routing_label_value="claude+isolated",
        launch_args=["--settings", "team.json"],
        old_config=_claude_native("/team.json"),
        new_config=_managed(MANAGED_B),
    )
    assert result.launch_args is None and result.managed_connection_id is None
    assert "is managed" in (result.note or "")


def test_managed_to_another_managed_connection_moves_the_label() -> None:
    result = rebind_connection(
        routing_label_value="claude+isolated",
        launch_args=["--model", "m"],
        old_config=_managed(MANAGED_A),
        new_config=_managed(MANAGED_B),
        managed_label_value=MANAGED_A,
    )
    assert result == ConnectionRebind(managed_connection_id=MANAGED_B)


def test_same_managed_connection_changes_nothing() -> None:
    result = rebind_connection(
        routing_label_value="claude+isolated",
        launch_args=None,
        old_config=_managed(MANAGED_A),
        new_config=_managed(MANAGED_A),
        managed_label_value=MANAGED_A,
    )
    assert result == ConnectionRebind()


class _Conversations:
    def __init__(self, labels: dict[str, str], args: list[str]) -> None:
        self.session = SimpleNamespace(labels=labels, terminal_launch_args=args)
        self.updated: list[str] | None = None
        self.set: dict[str, str] = {}
        self.deleted: list[str] = []

    def get_conversation(self, _id: str) -> SimpleNamespace:
        return self.session

    def update_conversation(self, _id: str, *, terminal_launch_args: list[str]) -> None:
        self.updated = terminal_launch_args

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


def _move(store: _Conversations, new: str | None) -> None:
    projects = _Projects({"a": _codex("team-a"), "b": _codex("team-b"), "plain": {}})
    rebind_session_project(
        store,
        projects,
        session_id="s",
        user_id="u",
        previous_project_id="a",
        new_project_id=new,
    )


def test_session_move_persists_new_args_and_clears_an_old_note() -> None:
    labels = {
        PROJECT_CONNECTION_LABEL_KEY: "codex+isolated",
        PROJECT_CONNECTION_NOTE_LABEL_KEY: "x",
    }
    store = _Conversations(labels, list(ARGS))
    _move(store, "b")
    assert store.updated == ["--model", "m", "--profile", "team-b"]
    assert store.deleted == [PROJECT_CONNECTION_NOTE_LABEL_KEY]


def test_session_move_to_an_incompatible_project_records_why() -> None:
    store = _Conversations({PROJECT_CONNECTION_LABEL_KEY: "codex+isolated"}, list(ARGS))
    _move(store, "plain")
    assert store.updated is None
    assert "keeps its codex connection" in store.set[PROJECT_CONNECTION_NOTE_LABEL_KEY]


def test_session_move_between_managed_connections_relabels_the_session() -> None:
    labels = {
        PROJECT_CONNECTION_LABEL_KEY: "claude+isolated",
        MANAGED_CONNECTION_LABEL_KEY: MANAGED_A,
    }
    store = _Conversations(labels, ["--model", "m"])
    rebind_session_project(
        store,
        _Projects({"a": _managed(MANAGED_A), "b": _managed(MANAGED_B)}),
        session_id="s",
        user_id="u",
        previous_project_id="a",
        new_project_id="b",
    )
    assert store.updated is None
    assert store.set == {MANAGED_CONNECTION_LABEL_KEY: MANAGED_B}


def test_a_managed_session_leaving_its_project_says_that_it_cannot_start_again() -> None:
    for new_config in (None, {"workspace": "/w"}):
        result = rebind_connection(
            routing_label_value="claude+isolated",
            managed_label_value=MANAGED_A,
            launch_args=[],
            old_config=_managed(MANAGED_A),
            new_config=new_config,
        )
        assert result.managed_connection_id is None
        assert "cannot start until its project binds" in (result.note or "")
