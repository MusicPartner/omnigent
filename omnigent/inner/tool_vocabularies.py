"""How each primary harness names its tool calls for policies.

Policies match these names, so they are public API: a harness keeps the names it sends today.
Registered by :mod:`omnigent._fork.tool_events`.
"""

from __future__ import annotations

from omnigent.runtime.tool_events import PolicyToolCall, ToolCallEvent, ToolVocabulary


class _Acp(ToolVocabulary):
    def exposes_question_tool(self, executor: object) -> bool:
        """The question tool is served on the Omnigent MCP relay, so only with the relay on."""
        config = getattr(executor, "_config", None)
        return bool(getattr(config, "omnigent_mcp", False))


class _Codex(ToolVocabulary):
    def policy_call(self, event: ToolCallEvent) -> PolicyToolCall:
        """Codex reports its shell as ``Bash``; on Windows that shell is PowerShell."""
        from omnigent.harnesses.codex_native.windows_hook_dialect import as_powershell_calls

        named = as_powershell_calls({"event": {"data": {"name": event.vendor_name}}})
        return PolicyToolCall(named["event"]["data"]["name"], dict(event.arguments))


class _Copilot(ToolVocabulary):
    def policy_call(self, event: ToolCallEvent) -> PolicyToolCall:
        """A pre-tool call gets the name of its permission request, which has one already."""
        if event.source == "permission_request":
            return super().policy_call(event)
        from omnigent.inner.copilot_tool_hook import hook_policy_input

        return PolicyToolCall(*hook_policy_input(event.vendor_name, dict(event.arguments)))


VOCABULARIES: tuple[ToolVocabulary, ...] = (
    _Acp("acp", "omnigent.inner.acp_executor.AcpExecutor"),
    ToolVocabulary("claude-sdk", "omnigent.inner.claude_sdk_executor.ClaudeSDKExecutor"),
    _Codex("codex", "omnigent.inner.codex_executor.CodexExecutor"),
    # A Copilot refusal belongs to one call; cancelling would drop its parallel requests.
    _Copilot(
        "copilot", "omnigent.inner.copilot_executor.CopilotExecutor", decline_cancels_turn=False
    ),
)
