"""Run the Copilot SDK and ACP permission paths through the tool-event dialects.

The wrappers stand at the patch keys the executors have today, until they call
:mod:`omnigent.runtime.tool_events` themselves. The logic lives in
:mod:`omnigent.inner.tool_event_wrappers`.
"""

# ruff: noqa: ARG001

from __future__ import annotations

from typing import Any

from omnigent._fork.patches import Patch, register


def _copilot_policy_input(original: Any, module: Any) -> Any:
    from omnigent.inner.tool_event_wrappers import wrap_permission_policy_input

    return wrap_permission_policy_input(original)


def _acp_tool_call(original: Any, module: Any) -> Any:
    from omnigent.inner.tool_event_wrappers import wrap_extract_tool_call

    return wrap_extract_tool_call(original)


register(
    Patch(
        "omnigent.inner.copilot_executor",
        "_permission_policy_input",
        _copilot_policy_input,
        "b8d1a64943ed20c5",
        "rename a Copilot permission request's policy input by the platform's dialects",
    )
)
register(
    Patch(
        "omnigent.inner.acp_executor",
        "AcpExecutor._extract_tool_call",
        _acp_tool_call,
        "5a345ffeaa3987b7",
        "rename an ACP permission request's policy input by the platform's dialects",
    )
)
