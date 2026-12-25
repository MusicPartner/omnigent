"""Moving a session to another project: what happens to its model connection.

A routed session keeps the connection it started with. Filing it under a project
that binds another managed connection of the same harness family changes the
connection at the next harness start. Otherwise the session keeps its connection
and says why.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from omnigent.project_connections import (
    MANAGED_CONNECTION_LABEL_KEY,
    PROJECT_CONNECTION_LABEL_KEY,
    PROJECT_CONNECTION_NOTE_LABEL_KEY,
    ProjectConnection,
    ProjectConnectionError,
    connections_from_config,
    host_configuration_ended,
    split_routing_label,
)


@dataclass(frozen=True)
class ConnectionRebind:
    """The result of a project change for a session's connection.

    :param note: Why the session kept its connection, or ``None`` when nothing needs saying.
    :param managed_connection_id: The managed connection to store in the session's
        :data:`MANAGED_CONNECTION_LABEL_KEY` label, or ``None`` to leave it.
    """

    note: str | None = None
    managed_connection_id: str | None = None


def _connections(config: Mapping[str, Any] | None) -> dict[str, ProjectConnection]:
    try:
        return connections_from_config(config)
    except ProjectConnectionError:
        return {}


def refuse_move_into_enforcing_project(
    *, routing_label_value: str | None, new_config: Mapping[str, Any] | None
) -> None:
    """Refuse filing an unrouted session under a project that enforces a connection.

    An unrouted session runs on its own credentials and keeps them across a move,
    which would break the project's enforce promise. Its harness is not known
    here, so any enforced connection refuses the move; a new session in the
    project is routed.

    :param routing_label_value: The session's routing label, or ``None`` when unrouted.
    :param new_config: The new project's ``config``, or ``None`` when unfiled.
    :raises ProjectConnectionError: When the session is unrouted and the project enforces.
    """
    if split_routing_label(routing_label_value)[0] is not None:
        return
    if any(connection.enforce for connection in _connections(new_config).values()):
        raise ProjectConnectionError(
            "The project enforces a model connection, and this session started without "
            "it, so it would keep running on its own credentials. Start a new session in "
            "the project instead."
        )


def rebind_connection(
    *,
    routing_label_value: str | None,
    new_config: Mapping[str, Any] | None,
    managed_label_value: str | None = None,
) -> ConnectionRebind:
    """Decide what a session's connection becomes when its project changes.

    A managed connection is delivered through the environment, so a session moves
    from one to another by its label alone.

    :param routing_label_value: The session's routing label, e.g. ``"codex+isolated"``,
        or ``None`` when it is not routed.
    :param managed_label_value: The session's managed connection id, or ``None``.
    :param new_config: The new project's ``config``, or ``None`` when unfiled.
    """
    family, _ = split_routing_label(routing_label_value)
    new_connections = _connections(new_config)
    if family is None:
        if not any(connection.managed for connection in new_connections.values()):
            return ConnectionRebind()
        return ConnectionRebind(
            note=(
                "This session started without a project connection, so it keeps its own "
                "credentials; the new project's connections apply to new sessions."
            )
        )
    if managed_label_value is None:
        return ConnectionRebind(note=host_configuration_ended(family))
    new = new_connections.get(family)
    if new is None or not new.managed:
        return ConnectionRebind(
            note=(
                f"The session keeps its managed {family} connection, which the new "
                "project does not bind, so it cannot start until its project binds "
                "that connection again."
            )
        )
    if new.connection_id == managed_label_value:
        return ConnectionRebind()
    return ConnectionRebind(managed_connection_id=new.connection_id)


def rebind_session_project(
    conversation_store: Any,
    project_store: Any,
    *,
    session_id: str,
    user_id: str | None,
    new_project_id: str | None,
) -> ConnectionRebind | None:
    """Apply a project change to a session's connection, after the move itself.

    A new connection takes effect when the harness next starts. The reason a session
    kept its connection is stored in :data:`PROJECT_CONNECTION_NOTE_LABEL_KEY`,
    which the session response carries. Blocking; call from a worker thread.

    :returns: What was applied, or ``None`` when the session or project store is missing.

    :param conversation_store: The conversation store.
    :param project_store: The project store, or ``None`` when projects are off.
    :param session_id: The moved session.
    :param user_id: The projects' owner.
    :param new_project_id: The project after the move, or ``None`` when unfiled.
    """
    session = conversation_store.get_conversation(session_id)
    if session is None or project_store is None:
        return None

    project = project_store.get(new_project_id, user_id=user_id) if new_project_id else None
    result = rebind_connection(
        routing_label_value=session.labels.get(PROJECT_CONNECTION_LABEL_KEY),
        new_config=project.config if project is not None else None,
        managed_label_value=session.labels.get(MANAGED_CONNECTION_LABEL_KEY),
    )
    if result.managed_connection_id is not None:
        conversation_store.set_labels(
            session_id, {MANAGED_CONNECTION_LABEL_KEY: result.managed_connection_id}
        )
    if result.note:
        conversation_store.set_labels(session_id, {PROJECT_CONNECTION_NOTE_LABEL_KEY: result.note})
    elif PROJECT_CONNECTION_NOTE_LABEL_KEY in session.labels:
        conversation_store.delete_label(session_id, PROJECT_CONNECTION_NOTE_LABEL_KEY)
    return result
