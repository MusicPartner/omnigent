"""Name shell calls ``PowerShell`` for policies on Windows.

The Copilot CLI and Codex run shell commands with PowerShell on Windows but name the tool
``shell`` and ``Bash`` on every platform, so the call is named ``PowerShell`` for the Windows
shell analysis. An ACP command keeps upstream's name ``sys_os_shell``, which the server reads
as PowerShell for a session on a Windows host (``omnigent.server.windows_host_shell``).
"""

from __future__ import annotations

from omnigent import _platform
from omnigent.runtime.tool_events import PolicyToolCall, ToolCallEvent

__all__ = ["WindowsShellDialect"]

# What a harness calls its shell tool.
_SHELL_NAMES = {
    "copilot": "shell",
    "codex": "Bash",
    "codex-native": "Bash",
}
_WINDOWS_SHELL_TOOL = "PowerShell"


class WindowsShellDialect:
    id = "windows-shell"

    def normalise(self, event: ToolCallEvent, call: PolicyToolCall) -> PolicyToolCall:
        if not _platform.IS_WINDOWS:
            return call
        if call.name == _SHELL_NAMES.get(event.harness):
            return PolicyToolCall(_WINDOWS_SHELL_TOOL, call.arguments)
        return call
