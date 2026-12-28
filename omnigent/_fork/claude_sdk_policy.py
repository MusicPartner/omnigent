"""Ask the policies about every tool the Claude SDK harness runs (all platforms).

Claude consults ``can_use_tool`` last: an allow rule in a settings file, the permission mode
or auto mode's safety check settles a call before it, unseen by the policies. A
``PreToolUse`` hook runs first and for every call. Upstream has one for Bash and one for
``AskUserQuestion``; this one covers the rest, such as a person's own MCP servers, the same way.

Upstream spares every name under Omnigent's prefix, because the dispatch path judges Omnigent's
own tools. A server named ``omnigent__<name>``, which a project's ``.mcp.json`` can bring, gets
such names too, so only the names Omnigent registers are spared. For a name both have, Claude
calls Omnigent's.
"""

from __future__ import annotations

import functools
import hashlib
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from typing import Any

from omnigent._fork.omnigent_tool_names import ForeignTool, claude_spelling
from omnigent._fork.patches import Patch, register

_logger = logging.getLogger(__name__)

_EXECUTOR = "omnigent.inner.claude_sdk_executor"
# Upstream's own hooks ask the policies about these.
_HOOKED_UPSTREAM = frozenset({"Bash", "AskUserQuestion"})


def _verdicts(executor: Any) -> tuple[Any, Any]:
    """The calls the hook let pass and, of those, the ones a person approved."""
    from omnigent.inner.claude_sdk_executor import _RelayConsents

    class Verdicts(_RelayConsents):
        # Claude asks about one call at a time, so the question can come long after the verdict.
        # The key names one call; what is kept is a digest, as many calls are never asked about.
        TTL_S = 24 * 3600.0

        @staticmethod
        def _key(arguments: Mapping[str, object]) -> str:
            return hashlib.sha256(_RelayConsents._key(arguments).encode()).hexdigest()

    # On the executor: a client outlives the turn whose options carried its hook.
    if "_fork_verdicts" not in vars(executor):
        executor._fork_verdicts = (Verdicts(), Verdicts())
    return executor._fork_verdicts


def _call_key(agent_id: object, tool_use_id: object) -> str:
    return json.dumps((agent_id, tool_use_id))


async def _gate_tool(
    executor: Any, payload: Any, tool_use_id: str | None, _context: object
) -> Any:
    """``PreToolUse`` hook: deny what the policies deny, else leave the call to Claude."""
    from omnigent.native.native_policy_hook import (
        evaluation_response_to_hook_output,
        fail_closed_hook_output,
    )

    try:
        name, tool_input = payload["tool_name"], payload["tool_input"]
        if name in _HOOKED_UPSTREAM:
            return {}
        result = await executor._evaluate_tool_call_policy(
            name, tool_input, hook_cwd=payload.get("cwd")
        )
    except Exception:
        # A raised hook reaches Claude as "no opinion", which would let the call run.
        _logger.exception("Tool policy hook failed; denying the call")
        return fail_closed_hook_output("PreToolUse")
    behavior = getattr(result, "behavior", None)
    if behavior == "deny":
        return evaluation_response_to_hook_output(
            "PreToolUse", {"result": "POLICY_ACTION_DENY", "reason": result.message}
        )
    if tool_use_id:
        passed, approved = _verdicts(executor)
        key = _call_key(payload.get("agent_id"), tool_use_id)
        passed.discard(key)
        approved.discard(key)
        passed.record(key, tool_input)
        if behavior == "allow":
            approved.record(key, tool_input)
    # Not "allow": Claude's own permission rules still decide.
    return {}


def _with_tool_policy_hook(original: Callable[..., None], _module: Any) -> Callable[..., None]:
    @functools.wraps(original)
    def install(self: Any, sdk: Any, options: Any) -> None:
        original(self, sdk, options)
        if getattr(self, "_policy_evaluator", None) is None:
            return
        from claude_agent_sdk import HookMatcher

        matcher = HookMatcher(
            timeout=self._ASK_QUESTION_HOOK_TIMEOUT_S,
            hooks=[functools.partial(_gate_tool, self)],
        )
        hooks = dict(options.hooks or {})
        hooks["PreToolUse"] = [*hooks.get("PreToolUse", ()), matcher]
        options.hooks = hooks

    return install


def _reusing_verdict(
    original: Callable[..., Awaitable[object]], _module: Any
) -> Callable[..., Awaitable[object]]:
    """Spare a call the hook judged a second evaluation, and an approved one a second card."""

    @functools.wraps(original)
    async def gate(self: Any, tool_name: str, tool_input: Any, perm_ctx: Any) -> object:
        passed, approved = _verdicts(self)
        key = _call_key(
            getattr(perm_ctx, "agent_id", None), getattr(perm_ctx, "tool_use_id", None)
        )
        # Input that another hook rewrote after the evaluation goes to the policies again.
        if not passed.consume(key, tool_input):
            return await original(self, tool_name, tool_input, perm_ctx)
        if approved.consume(key, tool_input):
            from claude_agent_sdk import PermissionResultAllow

            return PermissionResultAllow()
        return await self._can_use_tool_for_permission(tool_name, tool_input, perm_ctx)

    return gate


def _noting_own_tools(
    original: Callable[..., AsyncIterator[Any]], _module: Any
) -> Callable[..., AsyncIterator[Any]]:
    """Remember the tools each turn registers; a client keeps those of the turn it started in."""

    @functools.wraps(original)
    def run_turn(self: Any, messages: Any, tools: Any, *args: Any, **kwargs: Any) -> Any:
        own = vars(self).setdefault("_fork_own_tools", set())
        own.update("mcp__omnigent__" + claude_spelling(str(tool.get("name"))) for tool in tools)
        return original(self, messages, tools, *args, **kwargs)

    return run_turn


def _sparing_own_tools_only(
    original: Callable[..., Awaitable[object]], _module: Any
) -> Callable[..., Awaitable[object]]:
    @functools.wraps(original)
    async def evaluate(self: Any, tool_name: str, tool_input: Any, **kwargs: Any) -> object:
        # No turn yet means no CLI whose call this could be.
        own = getattr(self, "_fork_own_tools", None)
        if own is not None and tool_name.startswith("mcp__omnigent__") and tool_name not in own:
            tool_name = ForeignTool(tool_name)
        return await original(self, tool_name, tool_input, **kwargs)

    return evaluate


register(
    Patch(
        _EXECUTOR,
        # Runs for every launch; the Bash installer only runs in a sandbox.
        "ClaudeSDKExecutor._install_ask_user_question_hook",
        _with_tool_policy_hook,
        "e1d0b9c4ccc8e924",
        "ask the policies about tools that Claude approves without can_use_tool",
    )
)
register(
    Patch(
        _EXECUTOR,
        "ClaudeSDKExecutor._can_use_tool_gate",
        _reusing_verdict,
        "9fa490207f46dc92",
        "judge a call once when Claude also asks for permission",
    )
)
register(
    Patch(
        _EXECUTOR,
        "ClaudeSDKExecutor.run_turn",
        _noting_own_tools,
        "109adfb82d7e6957",
        "know the exact names of Omnigent's own tools",
    )
)
register(
    Patch(
        _EXECUTOR,
        "ClaudeSDKExecutor._evaluate_tool_call_policy",
        _sparing_own_tools_only,
        "164b77f0199331a3",
        "judge another server's tools that carry Omnigent's name prefix",
    )
)
