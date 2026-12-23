"""How each primary harness names its tool calls for policies, and answers an unsettled one.

Policies match these names, so they are public API: a harness keeps the names it sends today.
Registered by :mod:`omnigent._fork.tool_events`.
"""

from __future__ import annotations

from collections.abc import Mapping

from omnigent.runtime.tool_events import (
    PolicyToolCall,
    ToolCallEvent,
    ToolDecision,
    ToolVocabulary,
)


class _Acp(ToolVocabulary):
    def exposes_question_tool(self, executor: object) -> bool:
        """The question tool is served on the Omnigent MCP relay, so only with the relay on."""
        return bool(executor._config.omnigent_mcp)  # type: ignore[attr-defined]


class _Codex(ToolVocabulary):
    def policy_call(self, event: ToolCallEvent) -> PolicyToolCall:
        """A freeform tool such as ``apply_patch`` may send text instead of an object."""
        if isinstance(event.arguments, Mapping):
            return super().policy_call(event)
        return PolicyToolCall(event.vendor_name, event.arguments)

    def exposes_question_tool(self, executor: object) -> bool:  # noqa: ARG002
        """Codex has ``request_user_input``; its threads start with it enabled."""
        return True


class _Copilot(ToolVocabulary):
    def policy_call(self, event: ToolCallEvent) -> PolicyToolCall:
        """A pre-tool call gets the name of its permission request, which has one already."""
        if event.source == "permission_request":
            return super().policy_call(event)
        from omnigent.inner.copilot_tool_hook import hook_policy_input

        return PolicyToolCall(*hook_policy_input(event.vendor_name, dict(event.arguments)))


VOCABULARIES: tuple[ToolVocabulary, ...] = (
    # An ACP agent asks permission itself, so a call that policies did not settle is no
    # objection: the permission mode and the person decide it.
    _Acp(
        "acp",
        "omnigent.inner.acp_executor.AcpExecutor",
        on_error=ToolDecision("allow", "policy check failed"),
        on_unknown="allow",
        on_empty="allow",
        default_reason="",
        permission_error_raises=False,
        without_evaluator=ToolDecision("allow", ""),  # the agent's own permission request decides
    ),
    # The executor's own gate decides Claude's calls (``_evaluate_tool_call_policy``), not the
    # port. These are its answers, except that a failed evaluation raises there: its hooks refuse
    # the call and its permission callback hands the error to the SDK.
    ToolVocabulary(
        "claude-sdk",
        "omnigent.inner.claude_sdk_executor.ClaudeSDKExecutor",
        on_unknown="deny",
        on_empty="deny",
        without_evaluator=ToolDecision("allow", ""),  # the consent card decides
    ),
    # Codex runs its tools without asking, so only a verdict that allows lets a call through.
    _Codex(
        "codex",
        "omnigent.inner.codex_executor.CodexExecutor",
        on_error=ToolDecision("deny", "the policy evaluation failed"),
        on_unknown="deny",
        on_empty="deny",
        default_reason="",
    ),
    # A Copilot refusal belongs to one call; cancelling would drop its parallel requests.
    _Copilot(
        "copilot",
        "omnigent.inner.copilot_executor.CopilotExecutor",
        decline_cancels_turn=False,
        # In allow-all nothing else asks, so a verdict that cannot be read refuses the call.
        on_unknown="deny",
        on_empty="deny",
        without_evaluator=ToolDecision("allow", ""),  # Copilot's own permission request decides
    ),
)
