"""Evaluate every Copilot built-in tool call against Omnigent policies.

The Copilot CLI only sends a permission request for calls it considers risky, so
read-only shell commands never reached the policies. The SDK's ``preToolUse``
hook fires for every call; this module turns it into a policy check that maps
the call to the same ``(name, arguments)`` shape the permission path produces.
A call seen by both paths is evaluated once, so count-based policies stay exact.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from omnigent.native.native_policy_hook import decode_json_object_arguments
from omnigent.runtime.tool_events import (
    BridgePort,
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
    arguments = tool_arguments(tool_args)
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
        if not isinstance(tool_name, str) or tool_name in get_bridged_names():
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


def leaves_sandbox(arguments: Mapping[str, object]) -> bool:
    """Whether the model asks to run the call outside the sandbox (``requestSandboxBypass``)."""
    return any(value and "sandbox" in key.lower() for key, value in arguments.items())


def same_request(
    tool: str,
    arguments: dict[str, Any],  # type: ignore[explicit-any]
    request: Mapping[str, object],
    cwd: str,
) -> bool:
    """Whether the SDK's permission *request* is about *tool* with *arguments*; in doubt not."""
    from omnigent._fork.copilot_native_calls import same_call

    kind = request.get("kind")
    if kind in ("read", "url"):
        key = "path" if kind == "read" else "url"
        return _KIND_BY_TOOL.get(tool) == kind and arguments.get(key) == request.get(key)
    if kind == "shell":
        asked, given = "shell", {"command": request.get("fullCommandText")}
    elif kind == "write":
        asked, given = "edit", {"file_path": request.get("fileName"), "diff": request.get("diff")}
    elif kind == "mcp":
        asked = f"{request.get('serverName')}/{request.get('toolName')}"
        given = request.get("args") or {}
    else:
        return False
    return same_call(tool, arguments, {"toolName": asked, "toolInput": given, "cwd": cwd})


def remembered_tool(
    kind: str | None,
    name: str,
    arguments: Mapping[str, object],
    *,
    mode: str,
    of_sub_agent: bool,
) -> str | None:
    """The tool that "don't ask again" may cover for this call, ``None`` when it is always asked.

    That is a shell, or one tool of an MCP server. A file, a path or an address is asked about
    each time, and so is a call that leaves the sandbox. In assisted mode Copilot's review wants
    a person for just this call. A sub-agent's file can bring its own server of the same name.

    :param kind: Copilot's kind of the permission request, e.g. ``"shell"`` or ``"mcp"``.
    :param name: The tool, for an MCP tool with its server, e.g. ``"files/read"``.
    """
    if mode not in ("", "manual") or leaves_sandbox(arguments):
        return None
    return name if kind == "shell" or (kind == "mcp" and not of_sub_agent) else None


async def result_answer(port: BridgePort, payload: Mapping[str, Any]) -> dict[str, str] | None:  # type: ignore[explicit-any]
    """Answer Copilot's hook about a call that ended; ``None`` when no policy objects to it.

    The model gets a warning beside the result, as from Claude Code's hook. The result itself
    is not withheld.
    """
    call = PolicyToolCall(*hook_policy_input(payload["toolName"], payload.get("toolArgs")))
    outcome = (
        {"error": payload["error"]}
        if "error" in payload
        else {"tool_response": payload.get("toolResult")}
    )
    told = await port.post_tool(call, outcome)
    return {"additionalContext": told} if told else None


def tool_arguments(raw: object) -> dict[str, Any]:  # type: ignore[explicit-any]
    """The arguments of a call; ``apply_patch`` gets plain text, which policies and cards need."""
    arguments = decode_json_object_arguments(raw)
    if isinstance(arguments, dict):
        return dict(arguments)
    return {"input": arguments} if arguments else {}
