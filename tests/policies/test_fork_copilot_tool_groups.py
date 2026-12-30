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
        ("agent", "ask_user ask_user_question exit_plan_mode task_complete report_intent"),
        ("agent", "sql fetch_copilot_cli_documentation send_inbox read_inbox"),
        ("files_and_shell", "bash read_bash write_bash stop_bash list_bash"),
        ("files_and_shell", "powershell read_powershell write_powershell"),
        ("files_and_shell", "stop_powershell list_powershell"),
        ("files_and_shell", "view edit create apply_patch rg grep glob lsp semantic_code_search"),
        # It searches code on GitHub, so it leaves the folder.
        ("web", "lexical_code_search"),
        ("web", "web_fetch web_search"),
        # The policies on writes and commands may not see what these do.
        (None, "str_replace_editor execution_subagent search_code_subagent"),
        # The effect of the others outlives or leaves the session.
        (None, "session_store_sql store_memory vote_memory read_memories context_board"),
        (None, "create_session send_session_message run_dynamic_workflow extensions_manage"),
        (None, "manage_schedule image_generation dynamic_workflows_manage"),
    ],
)
def test_a_copilot_tool_is_in_its_own_group_only(group: str | None, tools: str) -> None:
    for tool in tools.split():
        name, arguments = hook_policy_input(tool, {"query": "SELECT 1"})
        event = {"type": "tool_call", "data": {"name": name, "arguments": arguments}}
        allowing = [each for each in TOOL_GROUPS if allow_only_tools(groups=[each])(event) is None]
        assert allowing == ([group] if group else []), tool


@pytest.mark.parametrize(
    ("database", "options", "allowed"),
    [
        ("session", {"groups": ["agent"]}, True),
        # The history of every past session.
        ("session_store", {"groups": ["agent"]}, False),
        ("session_store", {"groups": list(TOOL_GROUPS)}, False),
        ("session_store", {"groups": ["agent"], "tools": ["sql"]}, True),
    ],
)
def test_the_agent_group_gives_sql_only_the_sessions_own_database(
    database: str, options: dict[str, list[str]], allowed: bool
) -> None:
    name, arguments = hook_policy_input("sql", {"query": "SELECT 1", "database": database})
    event = {"type": "tool_call", "data": {"name": name, "arguments": arguments}}
    assert (allow_only_tools(**options)(event) is None) is allowed


@pytest.mark.parametrize(
    ("name", "arguments"),
    [
        # An agent's own tool, not Copilot's.
        ("mcp__omnigent__sql", {"query": "SELECT 1"}),
        ("mcp__omnigent__sql", {"query": "SELECT 1", "database": "session_store"}),
        # Nothing here says that the call stays in the session's own database.
        ("sql", None),
        ("sql", '{"database": "session_store"}'),
        ("sql", ["session_store"]),
        # What the policy hook makes of arguments it cannot read.
        hook_policy_input("sql", '{"query": "SELECT 1", "database": "session_st'),
        ("sql", {"query": "SELECT 1", "database": None}),
        ("sql", {"query": "SELECT 1", "database": ["session"]}),
        ("sql", {"query": "SELECT 1", "database": "Session"}),
    ],
)
def test_only_the_tools_list_allows_a_sql_call_that_is_not_plainly_the_sessions_own(
    name: str, arguments: object
) -> None:
    event = {"type": "tool_call", "data": {"name": name, "arguments": arguments}}
    assert allow_only_tools(groups=list(TOOL_GROUPS))(event) is not None
    assert allow_only_tools(groups=["agent"], tools=[name])(event) is None


def test_sql_without_a_database_is_the_sessions_own() -> None:
    event = {"type": "tool_call", "data": {"name": "sql", "arguments": {"query": "SELECT 1"}}}
    assert allow_only_tools(groups=["agent"])(event) is None
