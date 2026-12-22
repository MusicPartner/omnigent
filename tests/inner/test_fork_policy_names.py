"""Tool names are public API: policies match them, so each harness keeps the name it sends today.

Pins the policy input of the Copilot SDK pre-tool and permission paths, of ACP and of the Codex
SDK gate, through the installed fork wrappers and the Windows shell names, on both platforms.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from omnigent import _platform
from omnigent.inner.acp_executor import AcpAgentConfig, AcpExecutor
from omnigent.inner.codex_sdk_policy_hook import CodexPolicyGate
from omnigent.inner.copilot_executor import _permission_policy_input
from omnigent.inner.copilot_tool_hook import hook_policy_input
from omnigent.native import shell as native_shell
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


@pytest.mark.parametrize("is_windows", [True, False])
async def test_policy_names_of_the_codex_sdk(
    monkeypatch: pytest.MonkeyPatch, is_windows: bool
) -> None:
    monkeypatch.setattr(native_shell, "IS_WINDOWS", is_windows)
    seen: list[tuple[str, object]] = []

    async def evaluate(phase: str, data: dict[str, Any]) -> SimpleNamespace:
        seen.append((data["name"], data["arguments"]))
        return SimpleNamespace(action="POLICY_ACTION_ALLOW", reason=None)

    gate = CodexPolicyGate(SimpleNamespace(_policy_evaluator=evaluate))
    for name in ("Bash", "apply_patch", "mcp__github__create_issue", "sys_os_shell"):
        await gate.decide({"tool_name": name, "tool_input": {"command": "ls"}})

    # Omnigent's own sys_* tools are evaluated where the runner dispatches them.
    assert seen == [
        ("PowerShell" if is_windows else "Bash", {"command": "ls"}),
        ("apply_patch", {"command": "ls"}),
        ("mcp__github__create_issue", {"command": "ls"}),
    ]
