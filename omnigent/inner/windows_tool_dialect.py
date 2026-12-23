"""Name shell calls ``PowerShell`` for policies on Windows.

The Copilot CLI runs shell commands with PowerShell on Windows, so its shell request is
named ``PowerShell`` for the Windows shell analysis. An ACP permission request names a
tool by its human ``title``; the Copilot CLI uses the command text itself
(``"Remove-Item -Recurse x"``), so no shell policy matched it and a recursive delete got no
blast-radius verdict. A request of kind ``execute`` with a ``command`` runs that command in
the host's shell, which is PowerShell for the agents on Windows. Codex reports its shell as
``Bash`` on every platform.
"""

from __future__ import annotations

from omnigent import _platform
from omnigent.runtime.tool_events import PolicyToolCall, ToolCallEvent

__all__ = ["WindowsShellDialect"]

_COPILOT_SHELL_NAME = "shell"
_ACP_EXECUTE_KIND = "execute"
_WINDOWS_SHELL_TOOL = "PowerShell"


class WindowsShellDialect:
    id = "windows-shell"

    def normalise(self, event: ToolCallEvent, call: PolicyToolCall) -> PolicyToolCall:
        if event.harness == "codex":
            from omnigent.harnesses.codex_native.windows_hook_dialect import as_powershell_calls

            named = as_powershell_calls({"event": {"data": {"name": call.name}}})
            return PolicyToolCall(named["event"]["data"]["name"], call.arguments)
        if not _platform.IS_WINDOWS:
            return call
        copilot_shell = event.harness == "copilot" and call.name == _COPILOT_SHELL_NAME
        acp_command = (
            event.harness == "acp"
            and event.vendor_kind == _ACP_EXECUTE_KIND
            and isinstance(call.arguments.get("command"), str)
        )
        if copilot_shell or acp_command:
            return PolicyToolCall(_WINDOWS_SHELL_TOOL, call.arguments)
        return call
