"""Smart Routing stays off in a project that enforces a connection.

It sends prompt text to the router's own model, which the project's connection does not cover.
A session that asks for it is refused when it is created, continued or moved into the project.
A project can also start to enforce later: its running sessions keep working on their
connection, and nothing is sent to the router.

Runners and the CLI load this module too, so it imports the server's parts when it needs them.
"""

from __future__ import annotations

import functools
import json
from collections.abc import Mapping
from typing import Any

from omnigent._fork.patches import Patch, register

_REFUSED = (
    "This project requires its model connection. Smart Routing would send the prompt to a "
    "model outside it, so it can't be used here. Turn Smart Routing off and choose a model."
)
_UNREAD = "Omnigent could not check whether this project allows Smart Routing, so it was not used."


def refuse_smart_routing(session: Any, config: Mapping[str, Any] | None) -> None:
    """Refuse *session* in a project that enforces a connection when it asks for Smart Routing.

    :param session: A create request or a stored session.
    :param config: The project's ``config``, or ``None`` without a project.
    :raises ProjectConnectionError: When it asks for Smart Routing and the project enforces.
    """
    from omnigent.project_connections import ProjectConnectionError, connections_from_config

    asks = (
        getattr(session, "cost_control_mode_override", None) == "on"
        or getattr(session, "subagent_routing_override", None) == "on"
        or getattr(session, "harness_override", None) == "auto"
    )
    if asks and any(found.enforce for found in connections_from_config(config).values()):
        raise ProjectConnectionError(_REFUSED)


async def _reason_not_to_send(session_id: str | None) -> str | None:
    """Why no text of the session may go to the router now, or ``None`` when it may."""
    import asyncio

    from omnigent._fork import project_connection_enforce, project_connection_launch
    from omnigent.project_connections import ENFORCED_FAMILIES_UNREAD

    stores = project_connection_enforce._stores
    if session_id is None or stores is None or not project_connection_launch.server_enabled():
        return None
    session = await asyncio.to_thread(stores[1].get_conversation, session_id)
    if session is None or not (session.project_id or session.parent_conversation_id):
        return None
    families = await asyncio.to_thread(
        project_connection_enforce._enforced_families, session, *stores
    )
    if families == ENFORCED_FAMILIES_UNREAD:
        return _UNREAD
    return _REFUSED if families else None


def _resolve_project_session_create(original: Any, _module: Any) -> Any:
    @functools.wraps(original)
    async def resolve(**kwargs: Any) -> Any:
        from omnigent._fork.project_connection_launch import server_enabled

        resolved = await original(**kwargs)
        if server_enabled() and resolved.project is not None:
            refuse_smart_routing(resolved.body, resolved.project.config)
        return resolved

    return resolve


def _route_session_harness(original: Any, _module: Any) -> Any:
    @functools.wraps(original)
    async def route(user_message: str, *, session_id: str | None = None, **kwargs: Any) -> Any:
        if reason := await _reason_not_to_send(session_id):
            return None, None, None, reason
        return await original(user_message, session_id=session_id, **kwargs)

    return route


def _route_turn_or_decline(original: Any, _module: Any) -> Any:
    @functools.wraps(original)
    async def route(harness: str | None, user_message: str, **kwargs: Any) -> Any:
        if reason := await _reason_not_to_send(kwargs.get("session_id")):
            return None, None, reason
        return await original(harness, user_message, **kwargs)

    return route


def _resolve_turn_route(original: Any, _module: Any) -> Any:
    @functools.wraps(original)
    async def resolve(session_id: str, req: Any, **kwargs: Any) -> Any:
        if reason := await _reason_not_to_send(session_id):
            record = kwargs.get("record_decline")

            async def no_route(_harness: str, _prompt: str) -> tuple[None, None]:
                return None, None

            async def record_reason(_cause: str) -> None:
                if record is not None:
                    await record(reason)

            kwargs |= {"route_turn": no_route, "record_decline": record_reason}
        return await original(session_id, req, **kwargs)

    return resolve


def _decide_subagent(original: Any, module: Any) -> Any:
    @functools.wraps(original)
    async def decide(session_id: str, *args: Any, **kwargs: Any) -> Any:
        if reason := await _reason_not_to_send(session_id):
            return module._unavailable_decision(reason)
        return await original(session_id, *args, **kwargs)

    return decide


def _advise_models(original: Any, module: Any) -> Any:
    @functools.wraps(original)
    async def advise(rpc_id: Any, conv: Any, *args: Any, **kwargs: Any) -> Any:
        if reason := await _reason_not_to_send(conv.id):
            answer = {"router_on": False, "recommendations": [], "error": reason}
            return module._mcp_tool_result(rpc_id, json.dumps(answer))
        return await original(rpc_id, conv, *args, **kwargs)

    return advise


_SMART_ROUTING = "omnigent.server.smart_routing"
for _module_name, _attr, _factory, _fingerprint, _reason in (
    (
        "omnigent.server.routes._session_create_validation",
        "resolve_project_session_create",
        _resolve_project_session_create,
        "5001bf75bc5a3a91",
        "a new session with Smart Routing is refused before its prompt is sent",
    ),
    (
        _SMART_ROUTING,
        "route_session_harness",
        _route_session_harness,
        "d72daaf2cdc11626",
        "a session's first message is not routed outside an enforced connection",
    ),
    (
        _SMART_ROUTING,
        "route_turn_or_decline",
        _route_turn_or_decline,
        "f5b0fa81f6a88198",
        "a turn is not routed outside an enforced connection",
    ),
    (
        "omnigent.runner.turn_routing",
        "resolve_turn_route",
        _resolve_turn_route,
        "f4ba33efa2a5a526",
        "a prompt typed in the terminal is not routed outside an enforced connection",
    ),
    (
        "omnigent.runner.subagent_routing",
        "_decide",
        _decide_subagent,
        "3b0b6bddfa90bd9b",
        "a sub-agent's prompt is not routed outside an enforced connection",
    ),
    (
        "omnigent.server.routes._sessions.helpers",
        "_handle_advise_models_mcp",
        _advise_models,
        "455c78643d574c2c",
        "model advice sends no task text outside an enforced connection",
    ),
):
    register(Patch(_module_name, _attr, _factory, _fingerprint, _reason))
