"""The project a session is filed in, for the ``project`` key of the policy context."""

# ruff: noqa: ARG001

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from omnigent._fork.patches import Patch, register

if TYPE_CHECKING:
    from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore


def get_project_ref(
    self: SqlAlchemyConversationStore, conversation_id: str
) -> dict[str, str] | None:
    """The project a conversation is filed in, as ``{"id", "name"}``, or ``None``.

    :param conversation_id: The conversation, e.g. ``"conv_abc"``.
    """
    from sqlalchemy import select

    from omnigent.db.db_models import SqlProject, current_workspace_id

    meta = self._get_meta(conversation_id)
    if meta is None or not meta.project_id:
        return None
    with self._session("select_conversation_project_name") as session:
        name = session.scalar(
            select(SqlProject.name).where(
                SqlProject.workspace_id == current_workspace_id(),
                SqlProject.id == meta.project_id,
            )
        )
    return {"id": str(meta.project_id), "name": name} if name is not None else None


def _get_project_ref(original: Any, module: Any) -> Any:
    return get_project_ref


register(
    Patch(
        "omnigent.stores.conversation_store.sqlalchemy_store",
        "SqlAlchemyConversationStore.get_project_ref",
        _get_project_ref,
        None,
        "policies read the id and name of the session's project",
        create=True,
    )
)
