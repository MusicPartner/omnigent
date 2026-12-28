"""Keep an API caller's own tools off the names of the tools that the server judges.

The runner hands a call of a caller's tool back to the caller, so the server judges none of them.
The hook in :mod:`omnigent.inner.codex_sdk_policy_hook` leaves ``sys_`` tools, ``load_skill`` and
the tools of the agent's MCP servers to the server, and knows them by name alone. Upstream drops a
caller's tool only when the agent has a tool of that name, and an agent whose tools could not be
built has none.
"""

from __future__ import annotations

import functools
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from omnigent._fork import launch_notes
from omnigent._fork.patches import Patch, register

_logger = logging.getLogger(__name__)


def _name(tool: Any) -> str:
    function = tool.get("function") if isinstance(tool, dict) else None
    name = function.get("name") if isinstance(function, dict) else None
    return name if isinstance(name, str) else ""


def _without_reserved_names(
    original: Callable[..., Awaitable[list[Any]]], _module: Any
) -> Callable[..., Awaitable[list[Any]]]:
    from omnigent.debug_logging import current_session_id
    from omnigent.inner.codex_sdk_policy_hook import ON_EVERY_AGENT

    # The runner calls this right before it adds the caller's tools to the agent's.
    @functools.wraps(original)
    async def shape(schemas: Any, msg_body: Any, *, server_client: Any, agent_spec: Any) -> Any:
        shaped = await original(
            schemas, msg_body, server_client=server_client, agent_spec=agent_spec
        )
        # The tools of MCP servers are listed flat.
        reserved = {ON_EVERY_AGENT, *(tool.get("name") for tool in shaped)}
        tools = msg_body.get("tools") or []
        left_out = sorted(
            {name for name in map(_name, tools) if name.startswith("sys_") or name in reserved}
        )
        if left_out:
            msg_body["tools"] = [tool for tool in tools if _name(tool) not in left_out]
            names = ", ".join(left_out)
            session_id = current_session_id()
            _logger.warning("left out the caller's tools %s of session %s", names, session_id)
            if session_id:
                await launch_notes.post_note(
                    server_client,
                    session_id,
                    code="caller_tool_name_reserved",
                    note=f"These tools of the request were left out, because Omnigent or an MCP "
                    f"server of the agent uses their names: {names}. Give them other names.",
                    about=names,
                )
        return shaped

    return shape


register(
    Patch(
        "omnigent.runner.tool_dispatch",
        "shape_turn_browser_tools",
        _without_reserved_names,
        "682aa75520ad4ce5",
        "leave out an API caller's tools whose names belong to tools that the server judges",
    )
)
