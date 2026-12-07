"""Moving a session to another project: what happens to its model connection.

A routed session keeps the connection it started with. Filing it under another
project changes the connection only at the next harness start, and only when
the new project's connection is compatible: the same harness family, and the
same config isolation (a different config directory would orphan the running
thread). Otherwise the session keeps its connection and says why.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from omnigent.project_connections import (
    PROJECT_CONNECTION_LABEL_KEY,
    ProjectConnection,
    ProjectConnectionError,
    connections_from_config,
    split_routing_label,
)

#: Session label holding why the session kept its connection; empty when it did not.
PROJECT_CONNECTION_NOTE_LABEL_KEY = "omnigent.project_connection_note"

_SELECTOR_FLAGS = {"codex": ("--profile", "-p"), "claude": ("--settings",)}


@dataclass(frozen=True)
class ConnectionRebind:
    """The result of a project change for a session's connection.

    :param launch_args: The launch args to persist, or ``None`` to leave them.
    :param note: Why the session kept its connection, or ``None`` when nothing needs saying.
    """

    launch_args: list[str] | None = None
    note: str | None = None


def _connections(config: Mapping[str, Any] | None) -> dict[str, ProjectConnection]:
    try:
        return connections_from_config(config)
    except ProjectConnectionError:
        return {}


def _swap_selector(
    args: Sequence[str], family: str, old: ProjectConnection, new: ProjectConnection
) -> list[str] | None:
    """*args* with the old connection's selector value replaced, or ``None`` when absent."""
    flags = _SELECTOR_FLAGS[family]
    old_value, new_value = old.launch_args()[1], new.launch_args()[1]
    result = list(args)
    for index, arg in enumerate(result):
        if arg == "--":
            break
        if arg in flags and index + 1 < len(result) and result[index + 1] == old_value:
            result[index + 1] = new_value
            return result
        for flag in flags:
            if flag.startswith("--") and arg == f"{flag}={old_value}":
                result[index] = f"{flag}={new_value}"
                return result
    return None


def rebind_connection(
    *,
    routing_label_value: str | None,
    launch_args: Sequence[str] | None,
    old_config: Mapping[str, Any] | None,
    new_config: Mapping[str, Any] | None,
) -> ConnectionRebind:
    """Decide what a session's connection becomes when its project changes.

    :param routing_label_value: The session's routing label, e.g. ``"codex+isolated"``,
        or ``None`` when it is not routed.
    :param launch_args: The session's persisted launch args.
    :param old_config: The previous project's ``config``, or ``None`` when unfiled.
    :param new_config: The new project's ``config``, or ``None`` when unfiled.
    """
    family, isolated = split_routing_label(routing_label_value)
    new_connections = _connections(new_config)
    if family is None:
        if not new_connections:
            return ConnectionRebind()
        return ConnectionRebind(
            note=(
                "This session started without a project connection, so it keeps its own "
                "credentials; the new project's connections apply to new sessions."
            )
        )
    old = _connections(old_config).get(family)
    new = new_connections.get(family)
    if new is None:
        return ConnectionRebind(
            note=(
                f"The new project has no {family} connection; "
                f"the session keeps its {family} connection."
            )
        )
    if new.isolate_config != isolated:
        return ConnectionRebind(
            note=(
                f"The new project's {family} connection isolates its config directory "
                "differently, so the session keeps its current connection."
            )
        )
    if old is None:
        return ConnectionRebind(
            note=f"The previous project's {family} connection is gone; the session keeps its own."
        )
    if old.launch_args() == new.launch_args():
        return ConnectionRebind()
    swapped = _swap_selector(launch_args or [], family, old, new)
    if swapped is None:
        return ConnectionRebind(
            note="The session's launch arguments no longer name its connection, so it keeps them."
        )
    return ConnectionRebind(launch_args=swapped)


def rebind_session_project(
    conversation_store: Any,
    project_store: Any,
    *,
    session_id: str,
    user_id: str | None,
    previous_project_id: str | None,
    new_project_id: str | None,
) -> None:
    """Apply a project change to a session's connection, after the move itself.

    The new launch args take effect when the harness next starts. The reason a
    session kept its connection is stored in :data:`PROJECT_CONNECTION_NOTE_LABEL_KEY`,
    which the session response carries. Blocking; call from a worker thread.

    :param conversation_store: The conversation store.
    :param project_store: The project store, or ``None`` when projects are off.
    :param session_id: The moved session.
    :param user_id: The projects' owner.
    :param previous_project_id: The project before the move, or ``None``.
    :param new_project_id: The project after the move, or ``None`` when unfiled.
    """
    session = conversation_store.get_conversation(session_id)
    if session is None or project_store is None:
        return

    def config_of(project_id: str | None) -> Mapping[str, Any] | None:
        project = project_store.get(project_id, user_id=user_id) if project_id else None
        return project.config if project is not None else None

    result = rebind_connection(
        routing_label_value=session.labels.get(PROJECT_CONNECTION_LABEL_KEY),
        launch_args=session.terminal_launch_args,
        old_config=config_of(previous_project_id),
        new_config=config_of(new_project_id),
    )
    if result.launch_args is not None:
        conversation_store.update_conversation(session_id, terminal_launch_args=result.launch_args)
    if result.note:
        conversation_store.set_labels(session_id, {PROJECT_CONNECTION_NOTE_LABEL_KEY: result.note})
    elif PROJECT_CONNECTION_NOTE_LABEL_KEY in session.labels:
        conversation_store.delete_label(session_id, PROJECT_CONNECTION_NOTE_LABEL_KEY)
