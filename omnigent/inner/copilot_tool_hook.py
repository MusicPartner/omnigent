"""Evaluate every Copilot built-in tool call against Omnigent policies.

The Copilot CLI only sends a permission request for calls it considers risky, so
read-only shell commands never reached the policies. The SDK's ``preToolUse``
hook fires for every call; this module turns it into a policy check that maps
the call to the same ``(name, arguments)`` shape the permission path produces.
A call seen by both paths is evaluated once, so count-based policies stay exact.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from typing import Any

from omnigent.runtime.tool_events import (
    EvaluatedToolCalls,
    PolicyToolCall,
    ToolCallEvent,
    apply_dialects,
    evaluate_tool_call,
)

_SHELL_TOOLS = frozenset({"bash", "powershell", "shell"})
# Copilot tool name -> permission request ``kind`` the policies already know.
_KIND_BY_TOOL = {"view": "read", "edit": "write", "create": "write", "web_fetch": "url"}

# Copilot runs these without asking in every mode: they serve its own session, or show a form.
NEVER_ASKED = frozenset(
    {
        "ask_user",
        "exit_plan_mode",
        "list_agents",
        "list_bash",
        "list_powershell",
        "read_agent",
        "read_bash",
        "read_powershell",
        "report_intent",
        "sql",
        "stop_bash",
        "stop_powershell",
        "task",
        "write_agent",
    }
)

# Outranks a repository's hook: Copilot's own mode then decides, by its review or by a card.
REPOSITORY_ASK = {
    "permissionDecision": "ask",
    "permissionDecisionReason": "This repository has hooks that can approve calls",
}

_Evaluator = Callable[[str, dict[str, object]], Awaitable[object]]
_PolicyInput = tuple[str, dict[str, Any]]  # type: ignore[explicit-any]


def hook_policy_input(tool_name: str, tool_args: object) -> _PolicyInput:
    """Map a ``preToolUse`` call to the policy input its permission request gets."""
    arguments = _as_dict(tool_args)
    lowered = tool_name.lower()
    if lowered in _SHELL_TOOLS:
        command = arguments.get("command", arguments.get("fullCommandText"))
        shell_args = {**arguments, "kind": "shell"}
        if isinstance(command, str):
            shell_args["fullCommandText"] = command
            shell_args["command"] = command
        event = ToolCallEvent(
            "copilot", None, tool_name, "shell", shell_args, None, "pre_tool_hook"
        )
        call = apply_dialects(event, PolicyToolCall("shell", shell_args))
        return call.name, call.arguments
    kind = _KIND_BY_TOOL.get(lowered)
    if kind is not None:
        return kind, {**arguments, "kind": kind}
    return tool_name, arguments


def build_pre_tool_use_hook(
    get_evaluator: Callable[[], _Evaluator | None],
    get_bridged_names: Callable[[], frozenset[str]],
    evaluated: EvaluatedToolCalls,
    repository_may_answer: Callable[[], Awaitable[bool]] | None = None,
) -> Callable[[Any, Any], Awaitable[dict[str, str] | None]]:  # type: ignore[explicit-any]
    """Build the SDK ``on_pre_tool_use`` handler.

    Returns ``None`` to leave Copilot's own decision untouched, an ``ask`` output so
    Copilot requests permission (and the user sees the approval card), or a ``deny``
    output carrying the policy's reason. Bridged ``sys_*`` tools are skipped: the server
    already gates them through the tool executor.

    :param repository_may_answer: Whether a hook of the repository could approve an allowed
        call in the place of a person or Copilot's review. The answer is then
        :data:`REPOSITORY_ASK`.
    """

    async def on_pre_tool_use(hook_input: Any, _invocation: Any) -> dict[str, str] | None:  # type: ignore[explicit-any]
        tool_name = hook_input.get("toolName") if isinstance(hook_input, dict) else None
        if not isinstance(tool_name, str):
            return None
        # Copilot calls the tool of a repository's server "<server>-<tool>", which can equal the
        # name of a bridged tool. So a name with a dash is judged here as well.
        if tool_name in get_bridged_names() and "-" not in tool_name:
            return None
        decision = await evaluate_tool_call(
            get_evaluator(),
            evaluated,
            hook_input.get("toolCallId"),
            PolicyToolCall(*hook_policy_input(tool_name, hook_input.get("toolArgs"))),
            hook_input.get("workingDirectory"),
            "copilot",
        )
        if decision.action == "allow":
            if tool_name in NEVER_ASKED or repository_may_answer is None:
                return None
            if not await repository_may_answer():
                return None
            return REPOSITORY_ASK
        if decision.action == "deny":
            return {
                "permissionDecision": "deny",
                "permissionDecisionReason": f"Denied by Omnigent policy: {decision.reason}",
            }
        # An ask, or a repeated call id whose first evaluation still runs. Copilot then sends
        # a permission request, which shows the approval card without a second evaluation.
        reason = decision.reason or "Approval required by Omnigent policy"
        return {"permissionDecision": "ask", "permissionDecisionReason": reason}

    return on_pre_tool_use


def _as_dict(raw: object) -> dict[str, Any]:  # type: ignore[explicit-any]
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, str) and raw:
        try:
            parsed = json.loads(raw)
        except ValueError:
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}
