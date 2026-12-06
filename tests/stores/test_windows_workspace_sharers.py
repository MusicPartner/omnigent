"""Shared-worktree check for Windows host paths (fork patch on the SQLAlchemy store)."""

from __future__ import annotations

from omnigent.stores.conversation_store import sqlalchemy_store
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore

_HOST_ID = "c" * 32
_WORKTREE = "C:\\Users\\alice\\repo-worktrees\\feature-login"


def _session(store: SqlAlchemyConversationStore, workspace: str) -> str:
    return store.create_conversation(agent_id=None, host_id=_HOST_ID, workspace=workspace).id


def _in_use(store: SqlAlchemyConversationStore, mine: str, **flags: bool) -> bool:
    return store.has_other_live_session_in_workspace(
        host_id=_HOST_ID,
        workspace=_WORKTREE,
        exclude_conversation_id=mine,
        include_subdirectories=True,
        **flags,
    )


def test_unrelated_sessions_on_a_busy_host_do_not_keep_the_worktree(db_uri: str) -> None:
    store = SqlAlchemyConversationStore(db_uri)
    mine = _session(store, _WORKTREE)
    for index in range(sqlalchemy_store._WORKSPACE_SHARER_SCAN_LIMIT + 8):
        _session(store, f"C:\\Users\\alice\\project-{index}")
    assert not _in_use(store, mine)
    assert not _in_use(store, mine, include_archived=True)


def test_a_sharer_in_another_spelling_or_subfolder_keeps_the_worktree(db_uri: str) -> None:
    store = SqlAlchemyConversationStore(db_uri)
    mine = _session(store, _WORKTREE)
    for index in range(sqlalchemy_store._WORKSPACE_SHARER_SCAN_LIMIT + 8):
        _session(store, f"C:\\Users\\alice\\project-{index}")
    sharer = _session(store, "c:/users/ALICE/repo-worktrees/feature-login/src")
    _session(store, "C:\\Users\\alice\\repo-worktrees\\feature-login-2")
    assert _in_use(store, mine)
    store.update_conversation(sharer, archived=True)
    assert not _in_use(store, mine)
    assert _in_use(store, mine, include_archived=True)


def test_more_real_sharers_than_the_bound_answer_in_use(db_uri: str) -> None:
    store = SqlAlchemyConversationStore(db_uri)
    mine = _session(store, _WORKTREE)
    for _ in range(sqlalchemy_store._WORKSPACE_SHARER_SCAN_LIMIT):
        store.update_conversation(_session(store, _WORKTREE), archived=True)
    assert _in_use(store, mine)
