"""The tool allowlist does not take another server's tool for one of Omnigent's."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from omnigent.inner.qwen_executor import QwenExecutor
from tests.policies.builtins.test_tool_allowlist import _decision


@pytest.mark.parametrize(
    ("listed", "tool", "decision"),
    [
        ("github__*", "github__list", "abstain"),
        ("github__*", "mcp__omnigent__github__list", "DENY"),
        ("sys_*", "mcp__omnigent__sys_evil__run", "DENY"),
        ("mcp__omnigent__github__*", "mcp__omnigent__github__list", "abstain"),
        # Omnigent's own tool under its full name.
        ("sys_*", "mcp__omnigent__sys_session_list", "abstain"),
    ],
)
def test_a_foreign_tool_needs_its_full_name_listed(listed: str, tool: str, decision: str) -> None:
    assert _decision(tool, tools=[listed]) == decision


@pytest.mark.parametrize(
    ("tool", "allowed"),
    [
        ("mcp__omnigent__github__list_all", True),
        # Another server's, and one of Qwen's own.
        ("mcp__omnigent__github__drop", False),
        ("run_shell_command", False),
    ],
)
@pytest.mark.asyncio
async def test_qwen_may_use_a_listed_tool_of_omnigent(tool: str, allowed: bool) -> None:
    """Qwen asks with the full name, also for Omnigent's own tools."""
    executor = QwenExecutor()
    executor._omnigent_tools = [{"name": "github__list.all"}]

    async def judge(_phase: str, call: dict[str, Any]) -> SimpleNamespace:
        denied = _decision(call["name"], tools=["github__*"]) == "DENY"
        return SimpleNamespace(action=f"POLICY_ACTION_{'DENY' if denied else 'ALLOW'}")

    executor._policy_evaluator = judge
    request = {"toolCall": {"_meta": {"toolName": tool}, "rawInput": {}}}

    assert await executor._decide_permission(request) is allowed
    assert request["toolCall"]["_meta"]["toolName"] == tool
