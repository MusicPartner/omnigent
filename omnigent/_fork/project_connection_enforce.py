"""A native Claude or Codex start in a project that enforces a connection.

A session is checked against its project when it is created. Enforcing can be switched on
later, and a session's launch arguments can be replaced at any time, so every terminal
start is checked again: a session without the connection would run on the host's own login,
and some arguments leave the connection.

The server names the families the project enforces in the init envelope. A start without an
envelope reads the session, and only then its project. A start that cannot find out follows
what the runner last knew of the session, so a session whose project never enforced
anything is not held up. Native Copilot shares the project read and the refusals.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import functools
import logging
import urllib.parse
from collections.abc import Mapping, Sequence
from contextvars import ContextVar
from typing import Any

import httpx

from omnigent._fork.project_connection_launch import is_routed, server_enabled
from omnigent._fork.project_connection_runner import server_may_have_connections
from omnigent._fork.project_connections_topic import rule_of_turn
from omnigent.gateway_models import FAMILY_LABELS
from omnigent.project_connections import (
    ENFORCED_FAMILIES_LABEL_KEY,
    ENFORCED_FAMILIES_UNREAD,
    MANAGED_CONNECTION_LABEL_KEY,
    PROJECT_CONNECTION_LABEL_KEY,
    ProjectConnectionError,
    connection_owner,
    connections_from_config,
    refuse_launch_arguments,
    refused_launch_argument,
    session_project_id,
    split_routing_label,
    without_enforced_connection,
)
from omnigent.util.http_retry import wait_out_rate_limits

_logger = logging.getLogger(__name__)
_READ_TIMEOUT_S = 10.0


@dataclasses.dataclass
class _Start:
    """A native start, for the loader that reads its session."""

    family: str
    #: What a Claude start without an envelope read, and checked, before it changed anything.
    claude_metadata: Any = None


#: The native start in progress.
starting: ContextVar[_Start | None] = ContextVar("project_connection_starting", default=None)
#: Whether the project enforced the family when a start of the session last found out.
_last_known: dict[tuple[str, str], bool] = {}

# The server's project and session stores, while the feature is on.
_stores: tuple[Any, Any] | None = None


def configure_stores(project_store: Any, session_store: Any) -> None:
    """Record where this server process reads a session's project."""
    global _stores
    _stores = (project_store, session_store) if project_store and session_store else None


def _enforced_families(conversation: Any, project_store: Any, session_store: Any) -> str:
    """The label's value for *conversation*: its project's enforced families, comma-separated."""
    try:
        project_id = session_project_id(session_store, conversation)
        owner = connection_owner(session_store, conversation)
        project = project_store.get(project_id, user_id=owner) if project_id else None
        return _label_value(project.config if project is not None else {})
    except Exception:  # any store failure; the start then follows what the runner last knew
        _logger.warning("could not read the project of a starting session", exc_info=True)
        return ENFORCED_FAMILIES_UNREAD


def _label_value(config: dict[str, Any]) -> str:
    enforced = connections_from_config(config).items()
    return ",".join(family for family, found in enforced if found.enforce)


def wrap_session_init_payload_with_window(original: Any, _module: Any) -> Any:
    """Name the enforced families in the envelope of a session that has a project."""
    from omnigent.runner.session_init_protocol import SESSION_INIT_PAYLOAD_KEY

    @functools.wraps(original)
    async def build(
        payload: dict[str, object], conversation: Any, *, store_slots: Any = None
    ) -> dict[str, object]:
        body: dict[str, object] = await original(payload, conversation, store_slots=store_slots)
        envelope = body.get(SESSION_INIT_PAYLOAD_KEY)
        filed = conversation.project_id or conversation.parent_conversation_id
        if not server_enabled() or _stores is None or not filed or not isinstance(envelope, dict):
            return body
        async with store_slots or contextlib.nullcontext():
            families = await asyncio.to_thread(_enforced_families, conversation, *_stores)
        snapshot = envelope["snapshot"]
        labels = {**snapshot["labels"], ENFORCED_FAMILIES_LABEL_KEY: families}
        return {
            **body,
            SESSION_INIT_PAYLOAD_KEY: {**envelope, "snapshot": {**snapshot, "labels": labels}},
        }

    return build


async def _rule_for_turn(conversation: Any) -> dict[str, str]:
    """What the project of *conversation* enforces now, for the runner's next turn.

    While the feature is on it always answers, so a client cannot put an answer of its own
    into the message. Reads the stores only for a session that is in a project and has no
    connection.
    """
    if not server_enabled() or _stores is None:
        return {}
    if not (conversation.project_id or conversation.parent_conversation_id):
        families = ""
    elif is_routed(conversation.labels):
        families = ENFORCED_FAMILIES_UNREAD  # nothing to tell: it follows its connection
    else:
        families = await asyncio.to_thread(_enforced_families, conversation, *_stores)
    return {ENFORCED_FAMILIES_LABEL_KEY: families}


def wrap_message_to_runner(original: Any, _module: Any) -> Any:
    """Tell the runner with each message what the session's project enforces."""

    @functools.wraps(original)
    async def forward(session_id: str, conv: Any, *args: Any, **kwargs: Any) -> Any:
        token = rule_of_turn.set(await _rule_for_turn(conv))
        try:
            return await original(session_id, conv, *args, **kwargs)
        finally:
            rule_of_turn.reset(token)

    return forward


def unread_project(family: str | None = None) -> ProjectConnectionError:
    """The refusal of a start that could not find out whether the project enforces."""
    which = f"{FAMILY_LABELS[family]} connection" if family else "connections"
    return ProjectConnectionError(
        "The session was not started: Omnigent could not check the project's "
        f"{which}. Check that the host can reach the server, then "
        "start the session again."
    )


def is_routed_for(family: str, labels: Mapping[str, str]) -> bool:
    """Whether *labels* route the session through a managed connection of *family*."""
    routed, _ = split_routing_label(labels.get(PROJECT_CONNECTION_LABEL_KEY))
    return routed == family and bool(labels.get(MANAGED_CONNECTION_LABEL_KEY))


def refuse_enforced_start(family: str, launch_args: Sequence[str], *, routed: bool) -> None:
    """Refuse a start that would leave the connection its project enforces.

    :param launch_args: What a person or agent supplied, without Omnigent's own arguments.
    :param routed: Whether the session uses a managed connection of *family*.
    :raises ProjectConnectionError: For a session without the connection, or with an
        argument that leaves it.
    """
    if not routed:
        raise without_enforced_connection(family)
    refuse_launch_arguments(family, launch_args)


async def project_enforces(
    family: str, session: Mapping[str, Any], server_client: httpx.AsyncClient
) -> bool | None:
    """Whether the project of *session* enforces *family*; ``None`` when it cannot be read.

    :param session: The session as the server has it now.
    """
    if not await server_may_have_connections(server_client):
        return False
    try:
        config = await _project_config(server_client, session)
        binding = connections_from_config(config).get(family)
    except (httpx.HTTPError, ValueError, ProjectConnectionError) as exc:
        _logger.info("could not read the session's project: %s", type(exc).__name__)
        return None
    return binding is not None and binding.enforce


async def read_enforced_families(
    session: Mapping[str, Any], server_client: httpx.AsyncClient
) -> str:
    """The label's value for a session that a turn reads, as an init would bring it.

    It names nothing for a project of somebody else.
    """
    try:
        return _label_value(await _project_config(server_client, session))
    except _NotTheirs:
        return ""
    except (httpx.HTTPError, ValueError, ProjectConnectionError) as exc:
        _logger.info("could not read the session's project: %s", type(exc).__name__)
        return ENFORCED_FAMILIES_UNREAD


class _NotTheirs(ValueError):
    """The project or parent session is not the caller's own."""


async def _project_config(
    server_client: httpx.AsyncClient, session: Mapping[str, Any]
) -> dict[str, Any]:
    """The config of the session's project; a sub-agent is filed in none and uses its parent's."""

    async def read(path: str) -> dict[str, Any]:
        response = await wait_out_rate_limits(
            lambda: server_client.get(path, timeout=_READ_TIMEOUT_S), budget_s=_READ_TIMEOUT_S
        )
        if response.status_code == 404:
            raise _NotTheirs(path)
        found = response.raise_for_status().json()
        if not isinstance(found, dict):
            raise ValueError(f"{path} did not answer with an object")
        return found

    while not session.get("project_id") and session.get("parent_session_id"):
        parent = urllib.parse.quote(session["parent_session_id"], safe="")
        session = await read(f"/v1/sessions/{parent}?include_items=false")
    if not session.get("project_id"):
        return {}
    project = await read(f"/v1/projects/{urllib.parse.quote(session['project_id'], safe='')}")
    config = project.get("config")
    # A project shared with the caller comes with an empty config, whatever it enforces.
    if project.get("shared"):
        raise _NotTheirs("the project is shared")
    if not isinstance(config, dict):
        raise ValueError("the project's config cannot be read")
    return config


def _check(
    family: str, session_id: str, session: Mapping[str, Any], enforced: bool | None
) -> None:
    """Refuse the start of *session* when its project enforces *family*, or last did."""
    known = (session_id, family)
    if enforced is None:
        if _last_known.get(known):
            raise unread_project(family)
        return
    _last_known[known] = enforced
    if enforced:
        refuse_enforced_start(
            family,
            session.get("terminal_launch_args") or [],
            routed=is_routed_for(family, session.get("labels") or {}),
        )


async def check_read_session(
    session_id: str, session: Mapping[str, Any] | None, server_client: Any
) -> None:
    """Check the native start in progress against the session a loader just read.

    Does nothing outside a native Claude or Codex start. The project is read only for a
    session that could leave its connection.

    :param session: The server's answer, or ``None`` when the session could not be read.
    :raises ProjectConnectionError: When the start would leave an enforced connection.
    """
    start = starting.get()
    if start is None:
        return
    family = start.family
    if session is None:
        _check(family, session_id, {}, None)
    elif session.get("project_id") or session.get("parent_session_id"):
        args = session.get("terminal_launch_args") or []
        if (
            is_routed_for(family, session.get("labels") or {})
            and refused_launch_argument(family, args) is None
        ):
            return
        enforced = await project_enforces(family, session, server_client)
        _check(family, session_id, session, enforced)


def wrap_native_launch(family: str, original: Any, module: Any) -> Any:
    """Check each terminal start of *family*, on both ways a start learns its session."""

    @functools.wraps(original)
    async def launch(ctx: Any) -> Any:
        spec = getattr(ctx.agent_spec, "spec", ctx.agent_spec)
        if spec is not None and spec.executor.auth is not None:
            return await original(ctx)  # the agent's own credential wins over the project's
        if ctx.session_init is not None:
            session = ctx.session_init.snapshot.model_dump()
            stamped = session["labels"].get(ENFORCED_FAMILIES_LABEL_KEY)
            if stamped is not None:
                enforced = (
                    None if stamped == ENFORCED_FAMILIES_UNREAD else family in stamped.split(",")
                )
                _check(family, ctx.session_id, session, enforced)
            else:  # the session left its project, or the server has the feature off
                _last_known.pop((ctx.session_id, family), None)
        start = _Start(family)
        token = starting.set(start)
        try:
            if family == "claude" and ctx.session_init is None and ctx.server_client is not None:
                # Upstream loads the session after it has reset the bridge; a refusal comes first.
                start.claude_metadata = await module._load_legacy_claude_launch_metadata(
                    ctx.server_client, ctx.session_id
                )
            return await original(ctx)
        finally:
            starting.reset(token)

    return launch
