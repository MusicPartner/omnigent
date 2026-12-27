"""The tool allowlist does not take another server's tool for one of Omnigent's."""

from __future__ import annotations

import pytest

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
