"""Evaluate every Copilot built-in tool call against Omnigent policies.

The Copilot CLI only sends a permission request for calls it considers risky, so
read-only shell commands never reached the policies. The SDK's ``preToolUse``
hook fires for every call; this module turns it into a policy check that maps
the call to the same ``(name, arguments)`` shape the permission path produces.
A call seen by both paths is evaluated once, so count-based policies stay exact.
"""

from __future__ import annotations

import json
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from typing import Any

from omnigent.inner.windows_copilot_policy import shell_policy_input

_SHELL_TOOLS = frozenset({"bash", "powershell", "shell"})
# Copilot tool name -> permission request ``kind`` the policies already know.
_KIND_BY_TOOL = {"view": "read", "edit": "write", "create": "write", "web_fetch": "url"}
_MAX_REMEMBERED_CALLS = 2048

_Evaluator = Callable[[str, dict[str, object]], Awaitable[object]]
_PolicyInput = tuple[str, dict[str, Any]]  # type: ignore[explicit-any]


class EvaluatedToolCalls:
    """Bounded cache shared by the hook and permission callback."""

    def __init__(self) -> None:
        self._ids: OrderedDict[str, tuple[str, str]] = OrderedDict()
        self._agents: OrderedDict[str, str] = OrderedDict()

    def note_agent(self, tool_call_id: object, agent: object) -> None:
        """Remember which sub-agent made a call, so its approval card can name it."""
        if isinstance(tool_call_id, str) and isinstance(agent, str) and agent:
            self._agents[tool_call_id] = agent
            while len(self._agents) > _MAX_REMEMBERED_CALLS:
                self._agents.popitem(last=False)

    def agent_of(self, tool_call_id: object) -> str | None:
        return self._agents.get(tool_call_id) if isinstance(tool_call_id, str) else None

    def claim(self, tool_call_id: object) -> tuple[str, str] | None:
        """Return a previous verdict (or pending marker), or claim the call for evaluation."""
        if not isinstance(tool_call_id, str) or not tool_call_id:
            return None
        if tool_call_id in self._ids:
            return self._ids[tool_call_id]
        self._ids[tool_call_id] = ("pending", "")
        while len(self._ids) > _MAX_REMEMBERED_CALLS:
            self._ids.popitem(last=False)
        return None

    def record(self, tool_call_id: object, action: str, reason: str) -> None:
        if isinstance(tool_call_id, str) and tool_call_id in self._ids:
            self._ids[tool_call_id] = (action, reason)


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
        return shell_policy_input("shell", shell_args)
    kind = _KIND_BY_TOOL.get(lowered)
    if kind is not None:
        return kind, {**arguments, "kind": kind}
    return tool_name, arguments


def build_pre_tool_use_hook(
    get_evaluator: Callable[[], _Evaluator | None],
    get_bridged_names: Callable[[], frozenset[str]],
    evaluated: EvaluatedToolCalls,
    get_card: Callable[[], Callable[[str, dict[str, Any]], Awaitable[bool]] | None] | None = None,  # type: ignore[explicit-any]
) -> Callable[[Any, Any], Awaitable[dict[str, str] | None]]:  # type: ignore[explicit-any]
    """Build the SDK ``on_pre_tool_use`` handler.

    Returns ``None`` to leave Copilot's own decision untouched, an ``ask`` output so
    Copilot requests permission (and the user sees the approval card), or a ``deny``
    output carrying the policy's reason. Bridged ``sys_*`` tools are skipped: the server
    already gates them through the tool executor.
    """

    async def on_pre_tool_use(hook_input: Any, _invocation: Any) -> dict[str, str] | None:  # type: ignore[explicit-any]
        evaluator = get_evaluator()
        tool_name = hook_input.get("toolName") if isinstance(hook_input, dict) else None
        if evaluator is None or not isinstance(tool_name, str):
            return None
        call_id = hook_input.get("toolCallId")
        evaluated.note_agent(call_id, hook_input.get("agentType") or hook_input.get("agentId"))
        if tool_name in get_bridged_names():
            return None
        previous = evaluated.claim(call_id)
        if previous is not None:
            action, reason = previous
        else:
            name, arguments = hook_policy_input(tool_name, hook_input.get("toolArgs"))
            try:
                data: dict[str, object] = {"name": name, "arguments": arguments}
                if cwd := hook_input.get("workingDirectory"):
                    data["_hook_cwd"] = cwd
                verdict = await evaluator("PHASE_TOOL_CALL", data)
                action = getattr(verdict, "action", "") or ""
                reason = getattr(verdict, "reason", "") or "blocked by policy"
            except Exception:  # noqa: BLE001 — an unevaluable call is blocked, not run unchecked
                action, reason = "POLICY_ACTION_DENY", "policy check failed"
            evaluated.record(call_id, action, reason)
        card = get_card() if get_card is not None else None
        if previous is None and action == "POLICY_ACTION_ASK" and card is not None:
            # Copilot auto-approves everything in allow-all, so the card is asked here.
            if await card(name, arguments):
                return None
            return {
                "permissionDecision": "deny",
                "permissionDecisionReason": "Denied via Omnigent approval UI",
            }
        if previous is None and action == "POLICY_ACTION_ASK":
            # Copilot then sends a permission request, which shows the approval card;
            # this call id is already claimed, so the policy is not evaluated twice.
            return {"permissionDecision": "ask", "permissionDecisionReason": reason}
        if action != "POLICY_ACTION_DENY":
            return None
        return {
            "permissionDecision": "deny",
            "permissionDecisionReason": f"Denied by Omnigent policy: {reason}",
        }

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
