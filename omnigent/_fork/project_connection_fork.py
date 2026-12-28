"""Project connection of a forked session.

A fork takes the connection its project binds now, not the one its source started with.
A source that started on the host's own harness configuration also stored the flag that
picked it, which the fork does not copy.
"""

from __future__ import annotations

import asyncio
import functools
import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

from omnigent._fork.project_connection_create import ROUTING_LABEL_KEYS
from omnigent._fork.project_connection_smart_routing import refuse_smart_routing
from omnigent.gateway_models import FAMILY_LABELS
from omnigent.project_connections import (
    MANAGED_CONNECTION_LABEL_KEY,
    PROJECT_CONNECTION_LABEL_KEY,
    ProjectConnectionError,
    apply_project_connection_at_create,
    connections_enabled,
    connections_from_config,
    load_agent_spec,
    session_project_id,
    split_routing_label,
    split_selector_args,
)


@dataclass(frozen=True)
class ForkConnection:
    """What a fork changes about its source's connection and labels.

    :param dropped_label_keys: Source labels the fork must not copy.
    :param labels: Routing labels to stamp on the fork.
    """

    dropped_label_keys: frozenset[str] = frozenset()
    labels: Mapping[str, str] | None = None


def fork_harness(
    continuation_harness: str | None,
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
    source_labels: Mapping[str, str],  # noqa: ARG001 - the unattended patch reads it
    switching_agent: bool,  # noqa: ARG001 - the unattended patch reads it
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
    if agent_cache is None:
        from omnigent.runtime import get_agent_cache

        try:
            agent_cache = get_agent_cache()
        except RuntimeError:
            # No runtime (a bare server): the spec's executor.auth cannot be read.
            agent_cache = None
    logger = logger or logging.getLogger(__name__)
    spec = await load_agent_spec(base_agent, agent_cache, logger)
    if harness is None:
        from omnigent.server.launch_resolver import resolve_launch_harness

        harness = resolve_launch_harness(base_agent, None, spec)
    labels = await apply_project_connection_at_create(
        request=request,
        project_id=project_id,
        project_store=project_store,
        user_id=user_id,
        parent_session_id=None,
        sub_spec=None,
        own_spec=spec,
        agent=base_agent,
        agent_cache=agent_cache,
        selected_harness=harness,
        validated_launch_args=launch_args,
        logger=logger,
    )
    return ForkConnection(dropped_label_keys=ROUTING_LABEL_KEYS, labels=labels)


def without_host_selector(source: Any, args: list[str] | None) -> list[str] | None:
    """*args* without the flag that put *source* on the host's own harness configuration.

    The fork route also hands over arguments it derived from the source's, so the flag
    is known by its stored value; one that picks something else stays.

    :param source: The session being forked.
    :param args: The launch args the fork would start with.
    """
    family, _ = split_routing_label(source.labels.get(PROJECT_CONNECTION_LABEL_KEY))
    if family is None or MANAGED_CONNECTION_LABEL_KEY in source.labels:
        return args
    kept, picked = split_selector_args(args or [], family)
    _, stored = split_selector_args(source.terminal_launch_args or [], family)
    return kept if picked and set(picked) <= set(stored) else args


async def _refuse_to_leave_project(
    request: Any,
    project_store: Any,
    user_id: str | None,
    source: Any,
    connect: Callable[..., Awaitable[ForkConnection]],
) -> None:
    """Refuse the fork of a sub-agent whose project enforces the connection of the fork.

    A sub-agent uses the project of its parent, but its fork is filed in none, so nothing
    would keep the fork on the connection.

    :param connect: Resolves the fork's connection for a project.
    :raises ProjectConnectionError: When the fork would leave an enforced connection.
    """
    project_id = await asyncio.to_thread(
        session_project_id, request.app.state.conversation_store, source
    )
    if project_id is None or project_store is None:
        return
    project = await asyncio.to_thread(project_store.get, project_id, user_id=user_id)
    connections = connections_from_config(project.config if project is not None else {})
    if not any(connection.enforce for connection in connections.values()):
        return
    labels = (await connect(project_id=project_id)).labels or {}
    family, _ = split_routing_label(labels.get(PROJECT_CONNECTION_LABEL_KEY))
    if family is not None and connections[family].enforce:
        raise ProjectConnectionError(
            f"This project requires its {FAMILY_LABELS[family]} connection, and a fork of a "
            "sub-agent is in no project. Fork the main session instead."
        )


async def connect_fork(
    *,
    request: Any,
    project_store: Any,
    project_id: str | None,
    user_id: str | None,
    source: Any,
    switching_agent: bool,
    base_agent: Any,
    agent_cache: Any,
    continuation_harness: str | None,
    copy_model_settings: bool,
    launch_args: tuple[list[str] | None, bool],
    dropped_label_keys: frozenset[str],
    extra_labels: dict[str, str],
) -> tuple[frozenset[str], list[str] | None, bool]:
    """Give a fork its project's connection, merged into what the fork route already chose.

    :param source: The session being forked.
    :param continuation_harness: The harness a continuation keeps, or ``None``.
    :param copy_model_settings: Whether the fork copies the source's model settings.
    :param launch_args: The route's launch args and whether they override the source's.
    :param dropped_label_keys: Source labels the route already drops.
    :param extra_labels: The labels to stamp on the fork; the routing labels are added in place.
    :returns: The labels to drop, the launch args, and whether those override the source's.
    :raises ProjectConnectionError: When enforce cannot be satisfied for the fork.
    """
    # Only a continuation keeps its source's Smart Routing.
    if continuation_harness is not None and project_id and connections_enabled(request):
        project = await asyncio.to_thread(project_store.get, project_id, user_id=user_id)
        if project is not None:
            refuse_smart_routing(source, project.config)
    override, override_set = launch_args
    if override_set:
        started_with = override
    else:
        started_with = None if switching_agent else source.terminal_launch_args
    kept = without_host_selector(source, started_with)
    if not switching_agent and kept != started_with and connections_enabled(request):
        started_with = override = kept
        override_set = True
    connect = functools.partial(
        fork_connection,
        request=request,
        project_store=project_store,
        user_id=user_id,
        source_labels=source.labels,
        switching_agent=switching_agent,
        base_agent=base_agent,
        agent_cache=agent_cache,
        harness=fork_harness(continuation_harness, source.harness_override, copy_model_settings),
        launch_args=started_with,
    )
    if project_id is None and source.parent_conversation_id and connections_enabled(request):
        await _refuse_to_leave_project(request, project_store, user_id, source, connect)
    connection = await connect(project_id=project_id)
    extra_labels.update(connection.labels or {})
    return dropped_label_keys | connection.dropped_label_keys, override, override_set
