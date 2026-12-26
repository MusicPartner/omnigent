"""The Allowed Tools groups cover Copilot's own tools, under the names its policy hook reports.

Covers ``omnigent._fork.copilot_tool_groups``.
"""

from __future__ import annotations

import pytest

from omnigent.inner.copilot_tool_hook import hook_policy_input
from omnigent.policies.builtins.tool_allowlist import TOOL_GROUPS, allow_only_tools


@pytest.mark.parametrize(
    ("group", "tools"),
    [
        ("agent", "task read_agent write_agent stop_agent list_agents skill tool_search_tool"),
        ("agent", "ask_user exit_plan_mode task_complete report_intent"),
        ("files_and_shell", "bash read_bash write_bash stop_bash list_bash"),
        ("files_and_shell", "powershell read_powershell write_powershell"),
        ("files_and_shell", "stop_powershell list_powershell"),
        ("files_and_shell", "view edit create apply_patch rg grep glob lsp"),
        ("web", "web_fetch web_search"),
        # ``sql`` also reads the history of every past session; the others outlive or leave
        # the session.
        (None, "sql session_store_sql store_memory context_board manage_schedule"),
        (None, "create_session send_session_message run_dynamic_workflow extensions_manage"),
    ],
)
def test_a_copilot_tool_is_in_its_own_group_only(group: str | None, tools: str) -> None:
    for tool in tools.split():
        name, arguments = hook_policy_input(tool, {})
        event = {"type": "tool_call", "data": {"name": name, "arguments": arguments}}
        allowing = [each for each in TOOL_GROUPS if allow_only_tools(groups=[each])(event) is None]
        assert allowing == ([group] if group else []), tool
