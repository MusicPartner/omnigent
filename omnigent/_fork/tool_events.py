"""Register the harnesses' tool vocabularies and apply the dialects to ACP's permission path.

The wrapper stands at the patch key the executor has today, until it calls
:mod:`omnigent.runtime.tool_events` itself. The logic lives in
:mod:`omnigent.inner.tool_event_wrappers`.
"""

# ruff: noqa: ARG001

from __future__ import annotations

from typing import Any

from omnigent._fork.patches import Patch, register
from omnigent.inner.tool_vocabularies import VOCABULARIES
from omnigent.runtime.tool_events import register_vocabulary

for _vocabulary in VOCABULARIES:
    register_vocabulary(_vocabulary)


def _acp_tool_call(original: Any, module: Any) -> Any:
    from omnigent.inner.tool_event_wrappers import wrap_extract_tool_call

    return wrap_extract_tool_call(original)


register(
    Patch(
        "omnigent.inner.acp_executor",
        "AcpExecutor._extract_tool_call",
        _acp_tool_call,
        "5a345ffeaa3987b7",
        "rename an ACP permission request's policy input by the platform's dialects",
    )
)
