"""Shared-worktree check for Windows host paths, bounded by real sharers, not by host size.

The store's Windows branch cannot compare paths case-insensitively in SQL, so it fetches
every session on the host and filters afterwards. Its "too many candidates means in use"
bound then counted unrelated sessions: a host with 32 sessions never had a worktree
removed on archive or delete. Here the bound applies to sessions in the directory only.
"""

from __future__ import annotations

import functools
from pathlib import PureWindowsPath
from typing import Any


def wrap_has_other_live_session_in_workspace(original: Any, module: Any) -> Any:
    """Return the store method with the Windows branch filtering before the bound."""

    @functools.wraps(original)
    def has_other_live_session_in_workspace(
        self: Any,
        *,
        host_id: str,
        workspace: str,
        exclude_conversation_id: str,
        include_subdirectories: bool = False,
        include_archived: bool = False,
    ) -> bool:
        if not (include_subdirectories and PureWindowsPath(workspace).is_absolute()):
            return original(
                self,
                host_id=host_id,
                workspace=workspace,
                exclude_conversation_id=exclude_conversation_id,
                include_subdirectories=include_subdirectories,
                include_archived=include_archived,
            )
        normalized = workspace.replace("\\", "/").lower().rstrip("/")
        prefix = normalized + "/"
        metadata = module.SqlConversationMetadata
        with self._session("check_workspace_used_by_other_session") as meta_sess:
            rows = meta_sess.execute(
                module.select(metadata.id, metadata.workspace).where(
                    metadata.workspace_id == module.current_workspace_id(),
                    metadata.host_id == host_id,
                    metadata.workspace.is_not(None),
                    metadata.id != exclude_conversation_id,
                )
            )
            sharers = [
                candidate_id
                for candidate_id, candidate_workspace in rows
                if (path := candidate_workspace.replace("\\", "/").lower()) == normalized
                or path.startswith(prefix)
            ]
        if not sharers:
            return False
        if include_archived or len(sharers) >= module._WORKSPACE_SHARER_SCAN_LIMIT:
            return True
        conversation = module.SqlConversation
        with self._conv_session("check_workspace_sharers_are_archived") as conv_sess:
            return (
                conv_sess.scalar(
                    module.select(conversation.id)
                    .where(
                        conversation.workspace_id == module.current_workspace_id(),
                        conversation.id.in_(sharers),
                        conversation.archived.is_(False),
                    )
                    .limit(1)
                )
                is not None
            )

    return has_other_live_session_in_workspace
