"""Report Codex shell calls on Windows as PowerShell to the policy server.

Codex names its shell tool ``Bash`` in hook payloads on every platform, but on
Windows it runs the command with PowerShell. The server cannot see the host's
platform, so it would read PowerShell text as bash: ``$count = 3`` looks like
running the command stored in ``$count``. The hook runs on the host and knows.
"""

from __future__ import annotations

import functools
from collections.abc import Callable
from typing import TypeVar

from omnigent.native import shell as native_shell

_CODEX_SHELL_TOOL = "Bash"
_WINDOWS_SHELL_TOOL = "PowerShell"
_CALL_KEYS = ("data", "request_data")

_Request = TypeVar("_Request")


def as_powershell_calls(request: _Request) -> _Request:
    """
    Rename the Codex shell tool to ``PowerShell`` in an evaluation request.

    :param request: Evaluation request from ``hook_payload_to_evaluation_request``,
        e.g. ``{"event": {"type": "PHASE_TOOL_CALL", "data": {"name": "Bash", ...}}}``.
    :returns: The request, with each ``Bash`` call renamed, when on Windows.
    """
    if not native_shell.IS_WINDOWS or not isinstance(request, dict):
        return request
    event = request.get("event")
    if not isinstance(event, dict):
        return request
    for key in _CALL_KEYS:
        call = event.get(key)
        if isinstance(call, dict) and call.get("name") == _CODEX_SHELL_TOOL:
            event[key] = {**call, "name": _WINDOWS_SHELL_TOOL}
    return request


def wrap_evaluation_request(original: Callable[..., _Request]) -> Callable[..., _Request]:
    """Wrap the hook's payload conversion so Windows shell calls name PowerShell."""

    @functools.wraps(original)
    def hook_payload_to_evaluation_request(
        hook_event: str, payload: dict[str, object]
    ) -> _Request:
        return as_powershell_calls(original(hook_event, payload))

    return hook_payload_to_evaluation_request
