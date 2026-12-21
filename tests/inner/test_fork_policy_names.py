"""Tool names are public API: policies match them, so each harness keeps the name it sends today.

Pins the policy input of the Copilot SDK pre-tool and permission paths and of ACP, through the
installed fork wrappers and the registered Windows dialect, on both platforms.
"""

from __future__ import annotations

from typing import Any

import pytest

from omnigent import _platform
from omnigent.inner.acp_executor import AcpAgentConfig, AcpExecutor
from omnigent.inner.copilot_executor import _permission_policy_input
from omnigent.inner.copilot_tool_hook import hook_policy_input
from tests.inner.test_copilot_executor import _perm_request


@pytest.mark.parametrize("is_windows", [True, False])
def test_policy_names_per_harness(monkeypatch: pytest.MonkeyPatch, is_windows: bool) -> None:
    monkeypatch.setattr(_platform, "IS_WINDOWS", is_windows)
    shell = "PowerShell" if is_windows else "shell"
    command = {"kind": "shell", "fullCommandText": "ls", "command": "ls"}

    # Copilot SDK: pre-tool hook, then the permission request it maps to.
    assert hook_policy_input("bash", {"command": "ls"}) == (shell, command)
    assert hook_policy_input("view", {"path": "a"}) == ("read", {"path": "a", "kind": "read"})
    assert hook_policy_input("custom", {"x": 1}) == ("custom", {"x": 1})
    assert _permission_policy_input(_perm_request("shell", fullCommandText="ls")) == (
        shell,
        command,
    )
    assert _permission_policy_input(_perm_request("mcp", tool_name="fetch")) == (
        "fetch",
        {"kind": "mcp"},
    )

    # ACP: the agent's own title, or the shell on Windows for a command it executes.
    executor = AcpExecutor(AcpAgentConfig(command="agent"))

    def acp(tool_call: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        return executor._extract_tool_call({"toolCall": tool_call})

    run = {"title": "ls -la", "kind": "execute", "rawInput": {"command": "ls -la"}}
    assert acp(run) == (shell if is_windows else "ls -la", {"command": "ls -la"})
    assert acp({"title": "Reading a", "kind": "read"}) == ("Reading a", {})
    assert acp({"kind": "read"}) == ("read", {})
