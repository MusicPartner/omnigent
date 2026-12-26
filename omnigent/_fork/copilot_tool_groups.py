"""The Allowed Tools groups cover the built-in tools of the Copilot runtime.

Names and effects come from the tool descriptions in runtime 1.0.116, which SDK 2.0.3 pins,
and from the SDK's ``BUILTIN_TOOLS_ISOLATED`` list. ``sql`` stays out: it also reads the
history of every past session. So do the tools whose effect outlives or leaves the session.
"""

from __future__ import annotations

from collections.abc import Callable
from types import ModuleType

from omnigent._fork.patches import Patch, register

_AGENT = frozenset(
    {
        "ask_user",
        "exit_plan_mode",
        "list_agents",
        "read_agent",
        "report_intent",
        "skill",
        "stop_agent",
        "task",
        "task_complete",
        "tool_search_tool",
        "write_agent",
    }
)
# ``lsp`` can rename a symbol across files; the shell names act on a shell Copilot started.
_FILES_AND_SHELL = frozenset(
    {"lsp", "rg"}
    | {
        f"{verb}_{shell}"
        for verb in ("read", "write", "stop", "list")
        for shell in ("bash", "powershell")
    }
)
# What ``copilot_tool_hook`` calls ``web_fetch``, after its permission request's kind.
_WEB = frozenset({"url"})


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
