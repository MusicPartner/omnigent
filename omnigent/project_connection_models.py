"""The models a project's connection offers, and the picker rows that follow from them.

A connection declares its models in one of four places: a ``models`` list on
the connection, the ``model`` of a Codex profile in the host's ``config.toml``,
the ``model`` and tier ``env`` entries of a Claude settings file, or the models
of the managed connection it binds. The first model (or the managed
connection's default) is the default. A session without a connection keeps the harness's own
catalog.
"""

from __future__ import annotations

import asyncio
import json
import os
import tomllib
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fastapi import Request

from omnigent.project_connections import (
    ProjectConnection,
    ProjectConnectionError,
    connections_enabled,
    connections_from_config,
    harness_family,
)

if TYPE_CHECKING:
    from omnigent.entities import Conversation

# Claude settings ``env`` entries that name a model, default first.
_CLAUDE_MODEL_ENV = (
    "ANTHROPIC_MODEL",
    "ANTHROPIC_DEFAULT_OPUS_MODEL",
    "ANTHROPIC_DEFAULT_SONNET_MODEL",
    "ANTHROPIC_DEFAULT_HAIKU_MODEL",
    "ANTHROPIC_SMALL_FAST_MODEL",
)


def _codex_config_path() -> Path:
    home = os.environ.get("CODEX_HOME")
    return (Path(home) if home else Path.home() / ".codex") / "config.toml"


def _codex_profile_models(profile: str) -> list[str]:
    try:
        config = tomllib.loads(_codex_config_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    entry = (config.get("profiles") or {}).get(profile)
    model = entry.get("model") if isinstance(entry, dict) else None
    return [model] if isinstance(model, str) and model.strip() else []


def _claude_settings_models(path: str) -> list[str]:
    try:
        settings = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return []
    if not isinstance(settings, dict):
        return []
    env = settings.get("env")
    candidates = [settings.get("model")]
    if isinstance(env, dict):
        candidates.extend(env.get(name) for name in _CLAUDE_MODEL_ENV)
    return [value.strip() for value in candidates if isinstance(value, str) and value.strip()]


def declared_models(connection: ProjectConnection) -> list[str]:
    """The model ids a connection offers, default first, without duplicates.

    Reads the Codex profile or Claude settings file on this machine; a file
    that is missing or unreadable declares nothing.

    :param connection: A parsed project connection.
    """
    if connection.models:
        return list(connection.models)
    if connection.family == "codex":
        found = _codex_profile_models(str(connection.codex_profile))
    else:
        found = _claude_settings_models(str(connection.claude_settings))
    return list(dict.fromkeys(found))


def managed_model_ids(
    managed_connections: Any | None, connection_id: str, *, user_id: str | None
) -> list[str]:
    """The model ids of a managed connection visible to *user_id*, default first.

    Empty when the service is off, the connection is gone or lists no models.

    :param managed_connections: The ``ManagedConnections`` service, or ``None``.
    :param connection_id: The bound connection's id.
    :param user_id: The project's owner.
    """
    connection = (
        managed_connections.get(connection_id, user_id=user_id)
        if managed_connections is not None
        else None
    )
    if connection is None:
        return []
    ids = [str(model["id"]) for model in connection.models if model.get("id")]
    default = next((str(m["id"]) for m in connection.models if m.get("default")), None)
    return list(dict.fromkeys([default, *ids] if default else ids))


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
        rows.append(dict(match) if match is not None else {"id": model, "displayName": model})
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
    if connection is None:
        declared: list[str] = []
    elif connection.connection_id is not None:
        declared = managed_model_ids(
            managed_connections, connection.connection_id, user_id=user_id
        )
    else:
        declared = declared_models(connection)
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


async def narrow_model_options_for_project(
    request: Request,
    conv: Conversation,
    viewer_id: str | None,
    harness: str | None,
    options: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """A project's connection limits the models its sessions offer.

    Returns *options* unchanged while the feature is off or the session has no project.

    :param request: The incoming request.
    :param conv: The session's conversation.
    :param viewer_id: The project's owner, e.g. the requesting user.
    :param harness: The session's harness, e.g. ``"codex-native"``.
    :param options: The harness's own picker rows.
    """
    if conv.project_id is None or not connections_enabled(request):
        return [dict(option) for option in options]
    return await asyncio.to_thread(
        project_model_options_for_session,
        getattr(request.app.state, "project_store", None),
        project_id=conv.project_id,
        user_id=viewer_id,
        harness=harness,
        options=options,
        managed_connections=getattr(request.app.state, "managed_connections_store", None),
    )
