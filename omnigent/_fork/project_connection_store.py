"""What a project's delete also does to its sessions, in the same transaction."""

from __future__ import annotations

from sqlalchemy import update
from sqlalchemy.orm import Session

from omnigent.db.db_models import SqlConversationMetadata, current_workspace_id


def unfile_sessions(session: Session, project_id: str) -> None:
    """Unfile a deleted project's sessions, so none points at a missing project."""
    session.execute(
        update(SqlConversationMetadata)
        .where(
            SqlConversationMetadata.workspace_id == current_workspace_id(),
            SqlConversationMetadata.project_id == project_id,
        )
        .values(project_id=None)
    )
