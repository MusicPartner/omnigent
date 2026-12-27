"""The background title of a session stays on the session's own model access.

A title sends the start of the conversation to a model. Upstream makes the title of a native
Claude or Codex session with the host's own login. A session on a project's connection gets it
from the SDK harness of the same family instead, whose worker takes the connection. Where the
session itself could not run, no title is made, and the one from the first message stays.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

import httpx

from omnigent.inner.sdk_connection_handoff import HANDOFF_ENV
from omnigent.project_connections import (
    ENFORCED_FAMILIES_LABEL_KEY,
    PROJECT_CONNECTION_LABEL_KEY,
    ProjectConnectionError,
    split_routing_label,
)
from omnigent.runtime.launch_contributions import (
    SessionLaunchState,
    prepare_session,
    session_launch_state,
    session_route_ready,
)

_Launch = tuple[str, dict[str, str] | None]

#: The harness that makes a title on the connection, by connection family or session harness.
_TITLE_HARNESS = {
    "claude": "claude-sdk",
    "claude-sdk": "claude-sdk",
    "claude-native": "claude-sdk",
    "codex": "codex",
    "codex-native": "codex",
}


def _routed_family(state: SessionLaunchState | None) -> str | None:
    if state is None:
        return None
    return split_routing_label(state.labels.get(PROJECT_CONNECTION_LABEL_KEY))[0]


async def resolve_title_harness(
    resolve: Callable[..., Awaitable[_Launch]],
    server_client: httpx.AsyncClient | None,
    *,
    session_id: str,
    **launch: Any,
) -> _Launch:
    """The harness and spawn environment that make the title of a session.

    What *resolve* answers for the session, except on a project's connection.

    :param resolve: The runner's resolver, which takes *launch* and the session id.
    :raises ProjectConnectionError: When the title would leave the session's connection, or
        one that its project enforces.
    """

    async def resolved(**changed: Any) -> _Launch:
        return await resolve(session_id=session_id, **{**launch, **changed})

    known = session_launch_state(session_id)
    family = _routed_family(known)
    # A routed SDK session cannot be resolved before its route is there.
    found = await resolved() if family is None else None
    harness = _TITLE_HARNESS.get(family or (found[0] if found else ""))
    if harness is None:
        return found or (family or "", None)  # no title is made for a Copilot session
    # The last rule the server named counts; only an unread one is asked for again.
    state = await session_route_ready(
        session_id, harness, server_client, known.labels if known else {}
    )
    if state is None:
        return found or await resolved()
    if _routed_family(state) is not None:
        found = await _on_connection(state, session_id, harness, resolved)
    elif state.labels.get(ENFORCED_FAMILIES_LABEL_KEY):
        # A native spawn is not checked against the rule; the SDK harness's is.
        await resolved(harness_override=harness)
    title = found or await resolved()
    if session_launch_state(session_id) is not state:
        # Without its labels a closed session looks like one that has no connection.
        raise ProjectConnectionError("The session was closed before its title was made.")
    return title


async def _on_connection(
    state: SessionLaunchState,
    session_id: str,
    harness: str,
    resolved: Callable[..., Awaitable[_Launch]],
) -> _Launch:
    if state.route is None:
        # A native session fetches its key for its own launch only.
        state.preparing = None
        await prepare_session(session_id, harness)
    found = await resolved()
    if found[0] == harness:
        return found
    title = await resolved(harness_override=harness)
    if HANDOFF_ENV not in (title[1] or {}):
        # The host binds the SDK harness to a provider that this native session does not use.
        raise ProjectConnectionError("The title can't be made on the project's connection.")
    return title
