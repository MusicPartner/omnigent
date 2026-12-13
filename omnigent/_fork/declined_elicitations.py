"""Remember declined MCP policy questions so a retried call reads as denied.

An agent that retries a tool call after the person declined its policy question
would otherwise be told the question was "not found". The entries are bounded
and short-lived, and never grant anything.
"""

from __future__ import annotations

import cachetools

from omnigent.db.workspace_cache import WorkspaceScopedCache

# Declined elicitation id -> owning session id.
declined_mcp_elicitations: WorkspaceScopedCache[str, str] = WorkspaceScopedCache(
    lambda: cachetools.TTLCache(maxsize=512, ttl=600)
)


def note_declined(elicitation_id: str, session_id: str) -> None:
    """Record that *session_id*'s policy question *elicitation_id* was declined."""
    declined_mcp_elicitations[elicitation_id] = session_id


def was_declined(elicitation_id: str, session_id: str) -> bool:
    """Whether *session_id* declined the policy question *elicitation_id* recently."""
    return declined_mcp_elicitations.get(elicitation_id) == session_id
