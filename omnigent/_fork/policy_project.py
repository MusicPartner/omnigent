"""The session's project for the policy context, read only for a policy that can see it.

Upstream has no project in the context, so its own policies never look at it. A rule in
CEL and a function from outside the built-in policies may.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from omnigent.entities import Conversation
    from omnigent.spec.types import PolicySpec
    from omnigent.stores.conversation_store import ConversationStore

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
