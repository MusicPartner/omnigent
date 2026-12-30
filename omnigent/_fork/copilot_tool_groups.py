"""The Allowed Tools groups cover the built-in tools of the Copilot runtime.

Names and effects come from the tool descriptions in runtimes 1.0.116, which SDK 2.0.3 pins,
to 1.0.129, and from the SDK's ``BUILTIN_TOOLS_ISOLATED`` list. The tools whose effect outlives
or leaves the session stay out. So does ``sql`` on the history of every past session: a group
gives it only the session's own database, which holds the task list.
"""

from __future__ import annotations

import functools
from collections.abc import Callable
from types import ModuleType
from typing import Any

from omnigent._fork.patches import Patch, register

_AGENT = frozenset(
    {
        "ask_user",
        "ask_user_question",  # Omnigent's own, for an ACP agent
        "exit_plan_mode",
        "fetch_copilot_cli_documentation",
        "list_agents",
        "read_agent",
        "read_inbox",
        "report_intent",
        "send_inbox",
        "skill",
        "sql",
        "stop_agent",
        "task",
        "task_complete",
        "tool_search_tool",
        "write_agent",
    }
)
# ``lsp`` can rename a symbol across files; the shell names act on a shell Copilot started.
# ``semantic_code_search`` only reads.
# ``str_replace_editor`` and the execution and search subagents stay out: the policies that look at
# a write or a command do not know the first, and may not see what the subagents run.
_FILES_AND_SHELL = frozenset(
    {"lsp", "rg", "semantic_code_search"}
    | {
        f"{verb}_{shell}"
        for verb in ("read", "write", "stop", "list")
        for shell in ("bash", "powershell")
    }
)
# ``url`` is what ``copilot_tool_hook`` calls ``web_fetch``, after its permission request's kind.
# ``lexical_code_search`` searches the code that GitHub has indexed, not the folder's.
_WEB = frozenset({"lexical_code_search", "url"})


def _adds(tools: frozenset[str]) -> Callable[[frozenset[str], ModuleType], frozenset[str]]:
    return lambda original, _module: original | tools


for _attr, _tools in (
    ("_AGENT_TOOLS", _AGENT),
    ("_FILE_AND_SHELL_TOOLS", _FILES_AND_SHELL),
    ("_WEB_TOOLS", _WEB),
):
    register(
        Patch(
            "omnigent.policies.builtins.tool_allowlist",
            _attr,
            _adds(_tools),
            None,
            "the tool groups cover Copilot's own tools",
            layer=1,
        )
    )


def _own_database_only(original: Callable[..., Any], module: ModuleType) -> Callable[..., Any]:
    """Leave to the tools listed by name every ``sql`` but Copilot's on the session's database."""
    agents_own = f"{module._OMNIGENT_PREFIX}sql"

    def listed_only(data: dict[str, Any]) -> bool:
        if data.get("name") != "sql":
            return data.get("name") == agents_own
        args = data.get("arguments")
        # Every call has a query; the hook gives empty arguments when it cannot read them.
        return (
            not isinstance(args, dict)
            or "query" not in args
            or args.get("database", "session") != "session"
        )

    @functools.wraps(original)
    def allow_only_tools(**options: Any) -> Any:
        decide = original(**options)
        decide_by_name = original(**{**options, "groups": None})

        def evaluate(event: Any) -> Any:
            data = event.get("data")
            if isinstance(data, dict) and listed_only(data):
                return decide_by_name(event)
            return decide(event)

        return evaluate

    return allow_only_tools


register(
    Patch(
        "omnigent.policies.builtins.tool_allowlist",
        "allow_only_tools",
        _own_database_only,
        "a7c1a9d5ecf71178",
        "a tool group does not open the history of past Copilot sessions",
        layer=1,
    )
)
