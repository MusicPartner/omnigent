"""What a project write also does to its connections and sessions, in the same transaction."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sqlalchemy import update
from sqlalchemy.orm import Session

from omnigent.db.db_models import SqlConversationMetadata, current_workspace_id
from omnigent.project_connections import CONNECTIONS_KEY, KEEP_STORED_CONNECTIONS


def keep_stored_connections(
    requested: Mapping[str, Any] | None, config: dict[str, Any], stored: Mapping[str, Any]
) -> dict[str, Any]:
    """Add the stored connections to *config* when the route marked *requested* to keep them.

    :param requested: The config object the caller passed to the store's update.
    :param config: The config about to be written.
    :param stored: The project's config as the transaction read it.
    """
    if (
        KEEP_STORED_CONNECTIONS.get() is requested
        and CONNECTIONS_KEY not in config
        and stored.get(CONNECTIONS_KEY) is not None
    ):
        return {**config, CONNECTIONS_KEY: stored[CONNECTIONS_KEY]}
    return config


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
