"""A server that the company manages runs in Claude Code, whatever a person switched before.

Settings shows it as on and locked, and a denial in the session's settings would win over the
company's file.
"""

from __future__ import annotations

import functools
from collections.abc import Callable
from typing import Any

from omnigent._fork.patches import Patch, register


def _without_managed(original: Callable[..., Any], _module: Any) -> Callable[..., Any]:
    @functools.wraps(original)
    def _active_entries(harness: str, active_harnesses: Any) -> Any:
        from omnigent.host.mcp_inventory import managed_claude_mcp_config

        entries = original(harness, active_harnesses)
        if harness != "claude" or not entries:
            return entries
        _, managed = managed_claude_mcp_config()
        return [key for key in entries if key.plugin or key.server not in managed]

    return _active_entries


register(
    Patch(
        "omnigent.mcp_disabled_servers",
        "_active_entries",
        _without_managed,
        "39a4cc5708fc3318",
        "a switch from before does not keep a company's MCP server out of Claude Code",
    )
)
