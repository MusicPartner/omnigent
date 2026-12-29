"""The ACP permission gate: a ``session/request_permission`` decided by the tool-event port.

Stands in for ``AcpExecutor._decide_permission``. Every ACP agent's request takes this path;
:mod:`omnigent.inner.acp_copilot_policy_hook` adds what is special to the Copilot CLI.
"""

from __future__ import annotations

import contextvars
import functools
import logging
from typing import TYPE_CHECKING, Any

from omnigent.runtime.tool_events import ToolCallEvent, ToolDecision, tool_event_port

if TYPE_CHECKING:
    from omnigent.inner.acp_executor import AcpExecutor

_Params = dict[str, Any]  # type: ignore[explicit-any]

logger = logging.getLogger(__name__)

# ACP kinds whose target must be known: the executor names such a call or refuses it. A title
# never does, since the agent picks it (the Copilot CLI titles a command with its text).
CHANGING_KINDS = frozenset({"execute", "edit", "move", "delete"})

# The policy refusal of the permission request being decided in this task.
POLICY_REFUSAL: contextvars.ContextVar[ToolDecision | None] = contextvars.ContextVar(
    "acp_policy_refusal", default=None
)


def _with_patch_text(params: _Params) -> _Params:
    """Send a bare-string ``rawInput`` (an ``apply_patch`` body) as the ``patch`` argument.

    The executor reads targets only from an object, so it would refuse the patch.
    """
    request = params.get("toolCall")
    raw_input = request.get("rawInput") if isinstance(request, dict) else None
    if not isinstance(request, dict) or not isinstance(raw_input, str) or not raw_input:
        return params
    return {**params, "toolCall": {**request, "rawInput": {"patch": raw_input}}}


def permission_event(
    executor: AcpExecutor, params: _Params, tool: str | None = None
) -> ToolCallEvent | None:
    """The tool call an ACP agent asks permission for, or ``None`` when nothing names it.

    :param tool: The tool's name when the agent's adapter knows it; else the executor
        names the call from the protocol, never from its display title.
    """
    params = _with_patch_text(params)
    if tool is not None:
        identity = tool, executor._request_args(params)
    elif (identity := executor._extract_tool_call(params)) is None:
        return None
    name, arguments = identity
    request = params.get("toolCall")
    return ToolCallEvent(
        harness="acp",
        call_id=None,  # each request is evaluated, also a second one for the same call
        vendor_name=name,
        vendor_kind=request.get("kind") if isinstance(request, dict) else None,
        arguments=arguments,
        cwd=None,
        source="permission_request",
        # An agent's adapter may settle one request itself, as Kimi's does for its own reads.
        permission_mode=(
            "bypassPermissions"
            if executor._bypass_permissions
            else executor._config.permission_mode
        ),
    )


async def ask_person(
    executor: AcpExecutor, params: _Params, name: str, arguments: dict[str, Any]
) -> tuple[bool, str | None]:
    """The approval card, labelled with the agent's own title for the call."""
    return await executor._ask_user(executor._display_tool_name(params, name), arguments, params)


async def decide_permission(
    executor: AcpExecutor, params: _Params, event: ToolCallEvent | None
) -> tuple[bool, str | None]:
    """Decide a permission request by policy, then the mode, then the agent's own options.

    :param event: The call; ``None`` is refused, since no policy can match it.
    :returns: ``(allowed, option_id)``; *option_id* is the scope the user picked, if any.
    """
    if event is None:
        request = params.get("toolCall") or {}
        logger.warning(
            "acp permission denied: no protocol tool identity (title=%r, kind=%r, toolCallId=%r)",
            request.get("title"),
            request.get("kind"),
            request.get("toolCallId"),
        )
        POLICY_REFUSAL.set(None)
        return False, None
    can_ask = (
        executor._elicitation_handler is not None
        or executor._elicitation_choice_handler is not None
    )
    ask = functools.partial(ask_person, executor, params) if can_ask else None
    decision = await tool_event_port(executor).permission(event, ask)
    POLICY_REFUSAL.set(decision.policy_refusal)
    return decision.outcome == "approve_once", decision.option_id
