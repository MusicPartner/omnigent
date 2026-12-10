"""Project connection of a forked session.

A fork keeps its source's routing while it runs the same agent, since it stays
in the source's project. A fork that switches agent, or whose source was never
routed, takes the project's connection for its own harness like a new session:
a codex-routed source forked to a Claude agent never carries the codex connection.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from omnigent._fork.project_connection_create import ROUTING_LABEL_KEYS
from omnigent.project_connections import (
    PROJECT_CONNECTION_LABEL_KEY,
    apply_project_connection_at_create,
    connections_enabled,
)


@dataclass(frozen=True)
class ForkConnection:
    """What a fork changes about its source's connection.

    :param dropped_label_keys: Source labels the fork must not copy.
    :param labels: Routing labels to stamp on the fork.
    :param launch_args: The fork's launch args when the connection changed them, else ``None``.
    """

    dropped_label_keys: frozenset[str] = frozenset()
    labels: Mapping[str, str] | None = None
    launch_args: list[str] | None = None


def fork_harness(
    continuation_harness: str | None,
    *,
    source_harness_override: str | None,
    copy_model_settings: bool,
) -> str | None:
    """The harness a fork runs on when it is known before its agent is resolved.

    A continuation names it; otherwise a fork that copies the source's model
    settings also copies its ``harness_override``, which the agent spec does not show.

    :returns: The harness, or ``None`` to resolve it from the fork's agent.
    """
    if continuation_harness is not None:
        return continuation_harness
    return source_harness_override if copy_model_settings else None


async def fork_connection(
    *,
    request: Any,
    project_store: Any,
    project_id: str | None,
    user_id: str | None,
    source_labels: Mapping[str, str],
    switching_agent: bool,
    base_agent: Any,
    agent_cache: Any,
    harness: str | None,
    launch_args: list[str] | None,
    logger: logging.Logger | None = None,
) -> ForkConnection:
    """Decide the connection of a fork, refusing one that enforce cannot cover.

    :param request: The fork request.
    :param project_store: The project store, or ``None``.
    :param project_id: The fork's project, or ``None``.
    :param source_labels: The source session's labels.
    :param switching_agent: Whether the fork binds a different agent than its source.
    :param base_agent: The agent the fork runs.
    :param agent_cache: The agent cache, to read the spec's ``executor.auth``.
    :param harness: The fork's harness, or ``None`` to resolve it from *base_agent*.
    :param launch_args: The launch args the fork would start with.
    :param logger: Logger for an unreadable spec.
    :raises ProjectConnectionError: When enforce cannot be satisfied for the fork.
    """
    if not connections_enabled(request):
        return ForkConnection()
    if not switching_agent and PROJECT_CONNECTION_LABEL_KEY in source_labels:
        return ForkConnection()
    if agent_cache is None:
        from omnigent.runtime import get_agent_cache

        try:
            agent_cache = get_agent_cache()
        except RuntimeError:
            # No runtime (a bare server): the spec's executor.auth cannot be read.
            agent_cache = None
    if harness is None:
        from omnigent.server.routes._sessions.orchestration import _create_resolved_harness

        harness = _create_resolved_harness(base_agent, None, agent_cache)
    routed_args, labels = await apply_project_connection_at_create(
        request=request,
        project_id=project_id,
        project_store=project_store,
        user_id=user_id,
        parent_session_id=None,
        sub_spec=None,
        own_spec=None,
        agent=base_agent,
        agent_cache=agent_cache,
        selected_harness=harness,
        validated_launch_args=launch_args,
        logger=logger or logging.getLogger(__name__),
    )
    return ForkConnection(
        dropped_label_keys=ROUTING_LABEL_KEYS,
        labels=labels,
        launch_args=routed_args if routed_args != launch_args else None,
    )
