"""The models a project's connection offers, and the picker rows that follow from them.

The first model is the managed connection's default. A session without a managed
connection keeps the harness's own catalog.
"""

from __future__ import annotations

import asyncio
import functools
from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any, Protocol

from fastapi import Request

from omnigent.gateway_models import (
    backing_name,
    copilot_model_for,
    default_model_for,
    is_copilot_auto,
    models_for_family,
    offered_claude_name,
)
from omnigent.project_connections import (
    FAMILIES,
    ProjectConnectionError,
    connections_from_config,
    harness_family,
    is_routed_for,
    session_project_id,
)

if TYPE_CHECKING:
    from omnigent.entities import Conversation

NO_CONNECTION_MODELS = (
    "This project's connection offers no models for this harness: the gateway lists none "
    "and none are saved. Add them under Settings > Model connections."
)


class _NoModels(list[dict[str, Any]]):
    """No picker rows, because the connection offers none."""


def managed_model_ids(
    managed_connections: Any | None, connection_id: str, *, user_id: str | None, family: str
) -> list[str]:
    """The model ids a managed connection offers *family*, default first.

    Reads only the cached catalog and saved overrides. Empty when the service is
    off, the connection is gone or offers the harness no model.

    :param managed_connections: The ``ManagedConnections`` service, or ``None``.
    :param connection_id: The bound connection's id.
    :param user_id: The project's owner.
    :param family: The harness family, e.g. ``"codex"``.
    """
    connection = (
        managed_connections.get(connection_id, user_id=user_id)
        if managed_connections is not None
        else None
    )
    if connection is None:
        return []
    offered = models_for_family(connection.effective_models(), family)
    ids = [str(model["id"]) for model in offered if model.get("id")]
    default = default_model_for(offered, family)
    return list(dict.fromkeys([str(default["id"]), *ids] if default else ids))


def restrict_model_options(
    options: Sequence[Mapping[str, Any]], declared: Sequence[str]
) -> list[dict[str, Any]]:
    """Reduce picker rows to the declared models, the default first.

    A declared model the harness catalog has no row for (a gateway model name)
    gets a plain row, so the picker still offers it.

    :param options: The harness's picker rows, e.g. ``[{"id": "opus", "model": "x"}]``.
    :param declared: Declared model ids, default first; empty keeps *options*.
    """
    if not declared:
        return [dict(option) for option in options]
    rows: list[dict[str, Any]] = []
    for model in declared:
        match = next((o for o in options if model in (o.get("id"), o.get("model"))), None)
        row: dict[str, Any] = (
            dict(match) if match is not None else {"id": model, "displayName": model}
        )
        # The connection's default, listed first, is the one the picker preselects.
        row["isDefault"] = not rows
        rows.append(row)
    return rows


def project_model_options(
    options: Sequence[Mapping[str, Any]],
    *,
    project_config: Mapping[str, Any] | None,
    family: str | None,
    managed_connections: Any | None = None,
    user_id: str | None = None,
) -> list[dict[str, Any]]:
    """The picker rows for a session in a project with a connection for *family*.

    :param options: The harness's own picker rows.
    :param project_config: The project's ``config`` object, or ``None``.
    :param family: The harness family, e.g. ``"codex"``; ``None`` keeps *options*.
    :param managed_connections: The ``ManagedConnections`` service, for a managed binding.
    :param user_id: The project's owner, who must see the managed connection.
    """
    try:
        connection = connections_from_config(project_config).get(family or "")
    except ProjectConnectionError:
        connection = None
    declared: list[str] = []
    if connection is not None and connection.connection_id is not None:
        declared = managed_model_ids(
            managed_connections, connection.connection_id, user_id=user_id, family=family or ""
        )
        # An enforced connection never shows the host's catalog, whose names its gateway would
        # get. A passthrough Claude or Codex keeps that catalog: it is the harness's own.
        # Copilot's catalog has ``auto``, which works on the GitHub account only.
        if not declared and (connection.enforce or family == "copilot"):
            managed = (
                managed_connections.get(connection.connection_id, user_id=user_id)
                if managed_connections is not None
                else None
            )
            if family not in getattr(managed, "native_catalog_families", ()):
                return _NoModels()
    return restrict_model_options(options, declared)


def project_model_options_for_session(
    project_store: Any,
    *,
    project_id: str | None,
    user_id: str | None,
    harness: str | None,
    options: Sequence[Mapping[str, Any]],
    managed_connections: Any | None = None,
) -> list[dict[str, Any]]:
    """Picker rows for a session, limited to its project's connection models.

    Blocking (reads the project store); call from a worker thread.

    :param project_store: The project store, or ``None`` when projects are off.
    :param project_id: The session's project, or ``None``.
    :param user_id: The project's owner, e.g. the requesting user.
    :param harness: The session's harness, e.g. ``"codex-native"``.
    :param options: The harness's own picker rows.
    :param managed_connections: The ``ManagedConnections`` service, or ``None``.
    """
    if project_store is None or project_id is None:
        return [dict(option) for option in options]
    project = project_store.get(project_id, user_id=user_id)
    if project is None:
        return [dict(option) for option in options]
    return project_model_options(
        options,
        project_config=project.config,
        family=harness_family(harness),
        managed_connections=managed_connections,
        user_id=user_id,
    )


class _ModelListing(Protocol):
    models: list[dict[str, Any]]


async def with_project_models[Listing: _ModelListing](
    request: Request,
    listing: Listing,
    project_id: str | None,
    user_id: str | None,
    harness: str,
) -> Listing:
    """Limit a pre-launch model listing to the models of *project_id*'s connection.

    *listing* is returned as it is without a project.

    :param request: The incoming request.
    :param listing: The host's answer; its ``models`` are replaced, default first.
    :param project_id: The project the new session would join, or ``None``.
    :param user_id: The requesting user, who must own the project.
    :param harness: The canonical harness, e.g. ``"codex-native"``.
    """
    if project_id is not None:
        state = request.app.state
        listing.models = await asyncio.to_thread(
            project_model_options_for_session,
            getattr(state, "project_store", None),
            project_id=project_id,
            user_id=user_id,
            harness=harness,
            options=listing.models,
            managed_connections=getattr(state, "managed_connections_store", None),
        )
    return listing


async def narrow_model_options_for_project(
    request: Request,
    conv: Conversation,
    viewer_id: str | None,
    harness: str | None,
    options: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """A project's connection limits the models its sessions offer.

    Projects belong to the session's owner, so a collaborator viewing the
    session sees the same models as the owner. Returns *options* unchanged for a
    session that does not use the connection, and when neither the session nor its
    parent has a project.

    :param request: The incoming request.
    :param conv: The session's conversation.
    :param viewer_id: The requesting user; used when the session has no recorded owner.
    :param harness: The session's harness, e.g. ``"codex-native"``.
    :param options: The harness's own picker rows.
    """
    unfiled = conv.project_id is None and not getattr(conv, "parent_conversation_id", None)
    family = harness_family(harness)
    routed = family is not None and is_routed_for(family, conv.labels)
    if unfiled or not routed:
        return [dict(option) for option in options]
    from omnigent.server.routes._auth_helpers import get_session_owner_id

    state = request.app.state

    def narrowed() -> list[dict[str, Any]]:
        owner = get_session_owner_id(conv.id, getattr(state, "permission_store", None))
        return project_model_options_for_session(
            getattr(state, "project_store", None),
            project_id=session_project_id(getattr(state, "conversation_store", None), conv),
            user_id=owner if owner is not None else viewer_id,
            harness=harness,
            options=options,
            managed_connections=getattr(state, "managed_connections_store", None),
        )

    return await asyncio.to_thread(narrowed)


async def snapshot_model_options(
    request: Request | None,
    conv: Conversation,
    viewer_id: str | None,
    harness: str | None,
    options: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], str | None]:
    """A session's picker rows, and why its project's connection left none.

    Takes what :func:`narrow_model_options_for_project` takes.

    :param request: The incoming request; without one the rows stay as they are.
    :returns: The rows, and the reason they are empty or ``None``.
    """
    if request is None:
        return options, None
    rows = await narrow_model_options_for_project(request, conv, viewer_id, harness, options)
    return rows, NO_CONNECTION_MODELS if isinstance(rows, _NoModels) else None


def wrap_build_session_response(original: Callable[..., Any]) -> Callable[..., Any]:
    """Name the model that runs in a session on a connection, where it is not the one picked.

    A connection without the picked provider runs the same model of another one, and a Copilot
    session on ``auto`` runs the connection's default. An alias such as ``opus`` stays.
    """

    @functools.wraps(original)
    def build(*args: Any, **kwargs: Any) -> Any:
        response = original(*args, **kwargs)
        if any(is_routed_for(family, response.labels) for family in FAMILIES):
            offered = [{"id": row.id, "default": row.isDefault} for row in response.model_options]
            for name in ("model_override", "llm_model"):
                picked = getattr(response, name)
                if is_routed_for("copilot", response.labels) and is_copilot_auto(picked):
                    setattr(response, name, copilot_model_for(offered, picked))
                elif picked and backing_name(picked) != picked:
                    setattr(response, name, offered_claude_name(offered, picked) or picked)
        return response

    return build
