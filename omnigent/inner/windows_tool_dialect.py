"""Name shell calls ``PowerShell`` for policies on Windows.

The Copilot CLI and Codex run shell commands with PowerShell on Windows but name the tool
``shell`` and ``Bash`` on every platform, so the call is named ``PowerShell`` for the Windows
shell analysis. An ACP permission request names a tool by its human ``title``; the Copilot CLI
uses the command text itself (``"Remove-Item -Recurse x"``), so no shell policy matched it and
a recursive delete got no blast-radius verdict. A request of kind ``execute`` with a
``command`` runs that command in the host's shell, which is PowerShell for the agents on
Windows.
"""

from __future__ import annotations

from omnigent import _platform
from omnigent.runtime.tool_events import PolicyToolCall, ToolCallEvent

__all__ = ["WindowsShellDialect"]

# What a harness calls its shell tool.
_SHELL_NAMES = {"copilot": "shell", "codex": "Bash", "codex-native": "Bash"}
_ACP_EXECUTE_KIND = "execute"
_WINDOWS_SHELL_TOOL = "PowerShell"


class WindowsShellDialect:
    id = "windows-shell"

    def normalise(self, event: ToolCallEvent, call: PolicyToolCall) -> PolicyToolCall:
        if not _platform.IS_WINDOWS:
            return call
        acp_command = (
            event.harness == "acp"
            and event.vendor_kind == _ACP_EXECUTE_KIND
            and isinstance(call.arguments.get("command"), str)
        )
        if acp_command or call.name == _SHELL_NAMES.get(event.harness):
            return PolicyToolCall(_WINDOWS_SHELL_TOOL, call.arguments)
        return call
