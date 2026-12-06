"""Name an ACP agent's command execution ``PowerShell`` for policies on Windows.

An ACP permission request names a tool by its human ``title``; the Copilot CLI uses
the command text itself (``"Remove-Item -Recurse x"``), so no shell policy matched
it and a recursive delete got no blast-radius verdict. A request of kind
``execute`` with a ``command`` runs that command in the host's shell, which is
PowerShell for the agents on Windows.
"""

from __future__ import annotations

import functools
from collections.abc import Callable
from typing import Any

from omnigent import _platform

_EXECUTE_KIND = "execute"
_WINDOWS_SHELL_TOOL = "PowerShell"

_ToolCall = tuple[str, dict[str, Any]]  # type: ignore[explicit-any]


def shell_tool_call(params: dict[str, Any], tool_call: _ToolCall) -> _ToolCall:  # type: ignore[explicit-any]
    """
    Rename an ``execute`` request that carries a ``command`` on Windows.

    :param params: The ``session/request_permission`` params, e.g.
        ``{"toolCall": {"title": "echo hi", "kind": "execute", "rawInput": {...}}}``.
    :param tool_call: ``(name, arguments)`` the executor extracted.
    :returns: ``("PowerShell", arguments)`` for a Windows command, else ``tool_call``.
    """
    arguments = tool_call[1]
    request = params.get("toolCall")
    kind = request.get("kind") if isinstance(request, dict) else None
    if not _platform.IS_WINDOWS or kind != _EXECUTE_KIND:
        return tool_call
    if not isinstance(arguments.get("command"), str):
        return tool_call
    return _WINDOWS_SHELL_TOOL, arguments


def wrap_extract_tool_call(
    original: Callable[[Any, dict[str, Any]], _ToolCall],  # type: ignore[explicit-any]
) -> Callable[[Any, dict[str, Any]], _ToolCall]:  # type: ignore[explicit-any]
    """Wrap ``AcpExecutor._extract_tool_call`` with :func:`shell_tool_call`."""

    @functools.wraps(original)
    def _extract_tool_call(self: Any, params: dict[str, Any]) -> _ToolCall:  # type: ignore[explicit-any]
        return shell_tool_call(params, original(self, params))

    return _extract_tool_call
