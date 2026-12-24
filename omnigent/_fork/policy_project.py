"""The session's project for the policy context, read only for a policy that can see it.

Upstream has no project in the context, so its own policies never look at it. A rule in
CEL and a function from outside the built-in policies may.
"""

# ruff: noqa: ARG001

from __future__ import annotations

import logging
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from omnigent._fork.patches import Patch, register

if TYPE_CHECKING:
    from omnigent.entities import Conversation
    from omnigent.spec.types import PolicySpec
    from omnigent.stores.conversation_store import ConversationStore
    from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore

_logger = logging.getLogger(__name__)
_BUILTINS = "omnigent.policies.builtins."
_CEL = f"{_BUILTINS}cel."


def _may_read_project(spec: PolicySpec) -> bool:
    path = getattr(getattr(spec, "function", None), "path", "")
    return not path.startswith(_BUILTINS) or path.startswith(_CEL)


def project_ref(
    conversation_store: ConversationStore,
    conv: Conversation | None,
    specs: Iterable[PolicySpec] | None = None,
) -> dict[str, str] | None:
    """The conversation's project as ``{"id", "name"}`` for the policy context.

    :param conversation_store: The store; one without project lookup yields ``None``.
    :param conv: The conversation row, or ``None``.
    :param specs: The session's policies; ``None`` is returned without a read when none of
        them can see the project. ``None`` always reads.
    """
    if conv is None or not conv.project_id:
        return None
    if specs is not None and not any(map(_may_read_project, specs)):
        return None
    lookup: Any = getattr(conversation_store, "get_project_ref", None)  # type: ignore[explicit-any]
    if lookup is None:
        return None
    try:
        ref = lookup(conv.id)
    except Exception:
        # A project lookup must never break policy evaluation.
        _logger.warning("project lookup for policy context failed", exc_info=True)
        return None
    return ref if isinstance(ref, dict) else None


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
