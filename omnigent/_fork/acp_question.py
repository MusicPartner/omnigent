"""Let ACP agents ask the user through Omnigent's question card (all platforms).

The logic lives in :mod:`omnigent.inner.acp_question_tool`.
"""

# ruff: noqa: ARG001

from __future__ import annotations

from typing import Any

from omnigent._fork.patches import Patch, register

_EXECUTOR = "omnigent.inner.acp_executor"


def _session_mcp_servers(original: Any, module: Any) -> Any:
    from omnigent.inner import acp_question_tool

    return acp_question_tool.wrap_session_mcp_servers(original)


def _ask_user(original: Any, module: Any) -> Any:
    from omnigent.inner import acp_question_tool

    return acp_question_tool.wrap_ask_user(original)


register(
    Patch(
        _EXECUTOR,
        "AcpExecutor._session_mcp_servers",
        _session_mcp_servers,
        "f0b33a7870357c0b",
        "serve the ask_user_question tool on the Omnigent MCP relay",
    )
)
register(
    Patch(
        _EXECUTOR,
        "AcpExecutor._ask_user",
        _ask_user,
        "53412874a7e7e758",
        "allow the question tool's permission request without an approval card",
    )
)
