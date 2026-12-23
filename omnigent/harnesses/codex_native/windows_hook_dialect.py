"""Name the tool calls of the native Codex hook by the registered platform dialects.

Codex names its shell tool ``Bash`` in hook payloads on every platform, but on
Windows it runs the command with PowerShell. The server cannot see the host's
platform, so it would read PowerShell text as bash: ``$count = 3`` looks like
running the command stored in ``$count``. The hook runs on the host and knows.
"""

from __future__ import annotations

import functools
from collections.abc import Callable
from typing import TypeVar

from omnigent.runtime.tool_events import PolicyToolCall, ToolCallEvent, apply_dialects

_CALL_KEYS = ("data", "request_data")

_Request = TypeVar("_Request")


def apply_platform_tool_names(request: _Request) -> _Request:
    """
    Rename the tool calls of an evaluation request for the host's platform.

    :param request: Evaluation request from ``hook_payload_to_evaluation_request``,
        e.g. ``{"event": {"type": "PHASE_TOOL_CALL", "data": {"name": "Bash", ...}}}``.
    :returns: The request, with a ``Bash`` call named ``PowerShell`` on Windows.
    """
    event = request.get("event") if isinstance(request, dict) else None
    if not isinstance(event, dict):
        return request
    for key in _CALL_KEYS:
        call = event.get(key)
        if isinstance(call, dict) and isinstance(name := call.get("name"), str):
            seen = ToolCallEvent("codex-native", None, name, None, {}, None, "pre_tool_hook")
            event[key] = {**call, "name": apply_dialects(seen, PolicyToolCall(name, {})).name}
    return request


def wrap_evaluation_request(original: Callable[..., _Request]) -> Callable[..., _Request]:
    """Wrap the hook's payload conversion so its calls get the platform's names."""

    @functools.wraps(original)
    def hook_payload_to_evaluation_request(
        hook_event: str, payload: dict[str, object]
    ) -> _Request:
        return apply_platform_tool_names(original(hook_event, payload))

    return hook_payload_to_evaluation_request
