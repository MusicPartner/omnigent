"""The ACP permission gate: a ``session/request_permission`` decided by the tool-event port.

Stands in for ``AcpExecutor._decide_permission``. Every ACP agent's request takes this path;
:mod:`omnigent.inner.acp_copilot_policy_hook` adds what is special to the Copilot CLI.
"""

from __future__ import annotations

import contextvars
from typing import TYPE_CHECKING, Any

from omnigent.runtime.tool_events import ToolCallEvent, ToolDecision, tool_event_port

if TYPE_CHECKING:
    from omnigent.inner.acp_executor import AcpExecutor

_Params = dict[str, Any]  # type: ignore[explicit-any]
_PolicyInput = tuple[str, dict[str, Any]]  # type: ignore[explicit-any]

# The policy refusal of the permission request being decided in this task.
POLICY_REFUSAL: contextvars.ContextVar[ToolDecision | None] = contextvars.ContextVar(
    "acp_policy_refusal", default=None
)


def patch_text_call(params: _Params, tool_call: _PolicyInput) -> _PolicyInput:
    """
    Keep a bare-string ``rawInput`` (an ``apply_patch`` body) as the ``input`` argument.

    The executor reads only a dict ``rawInput``; without this a patch reached the
    policies with no path and ``worktree_guard`` judged it as a write to ``/``.

    :param params: The ``session/request_permission`` params.
    :param tool_call: ``(name, arguments)`` the executor extracted.
    :returns: ``(name, {"input": text})`` for a string ``rawInput``, else ``tool_call``.
    """
    request = params.get("toolCall")
    raw_input = request.get("rawInput") if isinstance(request, dict) else None
    if tool_call[1] or not isinstance(raw_input, str) or not raw_input:
        return tool_call
    return tool_call[0], {"input": raw_input}


def permission_event(executor: AcpExecutor, params: _Params) -> ToolCallEvent:
    """The tool call an ACP agent asks permission for."""
    name, arguments = patch_text_call(params, executor._extract_tool_call(params))
    request = params.get("toolCall")
    return ToolCallEvent(
        harness="acp",
        call_id=None,  # each request is evaluated, also a second one for the same call
        vendor_name=name,
        vendor_kind=request.get("kind") if isinstance(request, dict) else None,
        arguments=arguments,
        cwd=None,
        source="permission_request",
        permission_mode=executor._config.permission_mode,
    )


async def decide_permission(executor: AcpExecutor, params: _Params) -> tuple[bool, str | None]:
    """Decide a permission request by policy, then the mode, then the agent's own options.

    :returns: ``(allowed, option_id)``; *option_id* is the scope the user picked, if any.
    """
    option_id: str | None = None

    async def ask(name: str, arguments: dict[str, object]) -> bool:
        nonlocal option_id
        allowed, option_id = await executor._ask_user(name, arguments, params)
        return allowed

    can_ask = (
        executor._elicitation_handler is not None
        or executor._elicitation_choice_handler is not None
    )
    decision = await tool_event_port(executor).permission(
        permission_event(executor, params), ask if can_ask else None
    )
    POLICY_REFUSAL.set(decision.policy_refusal)
    return decision.outcome == "approve_once", option_id
