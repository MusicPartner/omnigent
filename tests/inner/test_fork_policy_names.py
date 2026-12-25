"""Tool names are public API: policies match them, so each harness keeps the name it sends today.

Pins the policy input of the Copilot SDK pre-tool and permission paths, of ACP and of the Codex
SDK gate, through the installed fork wrappers and the Windows shell names
(``omnigent.inner.windows_tool_dialect``), on both platforms, and the names of the four
registered vocabularies.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from omnigent import _platform
from omnigent.inner.acp_executor import AcpAgentConfig, AcpExecutor
from omnigent.inner.claude_sdk_executor import ClaudeSDKExecutor
from omnigent.inner.codex_executor import CodexExecutor
from omnigent.inner.codex_sdk_policy_hook import CodexPolicyGate
from omnigent.inner.copilot_executor import CopilotExecutor
from omnigent.inner.copilot_tool_hook import hook_policy_input
from omnigent.inner.executor import Executor
from omnigent.inner.tool_event_wrappers import permission_event
from omnigent.runtime.tool_events import (
    BridgePort,
    ToolCallEvent,
    apply_dialects,
    tool_event_port,
    vocabulary_for,
    vocabulary_of,
)
from tests.inner.test_codex_sdk_policy_hook import _FORCE_PUSH, _decision, _Owner, _pre_tool_use
from tests.inner.test_copilot_executor import _perm_request
from tests.inner.test_copilot_executor_windows import permission_policy_input

_LS = {"command": "ls"}


@pytest.mark.parametrize("is_windows", [True, False])
async def test_policy_names_per_harness(monkeypatch: pytest.MonkeyPatch, is_windows: bool) -> None:
    monkeypatch.setattr(_platform, "IS_WINDOWS", is_windows)
    shell = "PowerShell" if is_windows else "shell"
    command = {"kind": "shell", "fullCommandText": "ls", "command": "ls"}

    # Copilot SDK: pre-tool hook, then the permission request it maps to.
    assert hook_policy_input("bash", {"command": "ls"}) == (shell, command)
    assert hook_policy_input("view", {"path": "a"}) == ("read", {"path": "a", "kind": "read"})
    assert hook_policy_input("custom", {"x": 1}) == ("custom", {"x": 1})
    for request, name, arguments in (
        (_perm_request("shell", fullCommandText="ls"), shell, command),
        (_perm_request("mcp", tool_name="fetch"), "fetch", {"kind": "mcp"}),
    ):
        asked = await permission_policy_input(monkeypatch, request)
        assert asked == {"name": name, "arguments": arguments}

    # ACP: upstream's canonical name of the protocol kind, never the agent's title.
    executor = AcpExecutor(AcpAgentConfig(command="agent"))

    def acp(tool_call: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        event = permission_event(executor, {"toolCall": tool_call})
        assert event is not None
        call = tool_event_port(executor).policy_call(event)
        return call.name, call.arguments

    run = {"title": "ls -la", "kind": "execute", "rawInput": {"command": "ls -la"}}
    assert acp(run) == ("sys_os_shell", {"command": "ls -la"})
    read = {"title": "Reading a", "kind": "read", "rawInput": {"path": "a"}}
    assert acp(read) == ("sys_os_read", {"path": "a", "paths": ["a"]})
    assert permission_event(executor, {"toolCall": {"title": "a", "kind": "read"}}) is None


@pytest.mark.parametrize("is_windows", [True, False])
async def test_policy_names_of_the_codex_sdk(
    monkeypatch: pytest.MonkeyPatch, is_windows: bool
) -> None:
    monkeypatch.setattr(_platform, "IS_WINDOWS", is_windows)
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


@pytest.mark.parametrize(
    "harness,source,vendor_name,arguments,windows,posix",
    [
        ("acp", "permission_request", "Reading a", {}, "Reading a", "Reading a"),
        ("claude-sdk", "pre_tool_hook", "Bash", _LS, "Bash", "Bash"),
        ("claude-sdk", "pre_tool_hook", "PowerShell", _LS, "PowerShell", "PowerShell"),
        ("claude-sdk", "pre_tool_hook", "mcp__gh__x", {}, "mcp__gh__x", "mcp__gh__x"),
        ("codex", "pre_tool_hook", "Bash", _LS, "PowerShell", "Bash"),
        ("codex", "pre_tool_hook", "apply_patch", _LS, "apply_patch", "apply_patch"),
        ("copilot", "pre_tool_hook", "bash", _LS, "PowerShell", "shell"),
        ("copilot", "pre_tool_hook", "powershell", _LS, "PowerShell", "shell"),
        ("copilot", "pre_tool_hook", "view", {}, "read", "read"),
        ("copilot", "pre_tool_hook", "edit", {}, "write", "write"),
        ("copilot", "pre_tool_hook", "create", {}, "write", "write"),
        ("copilot", "pre_tool_hook", "web_fetch", {}, "url", "url"),
        ("copilot", "pre_tool_hook", "custom", {}, "custom", "custom"),
        # The executor has already mapped a permission request: an MCP tool named ``view``
        # is not a file read.
        ("copilot", "permission_request", "view", {}, "view", "view"),
    ],
)
def test_vocabulary_names(
    monkeypatch: pytest.MonkeyPatch,
    harness: str,
    source: Any,
    vendor_name: str,
    arguments: dict[str, object],
    windows: str,
    posix: str,
) -> None:
    vocabulary = vocabulary_for(harness)
    assert vocabulary is not None
    event = ToolCallEvent(harness, "c", vendor_name, None, arguments, None, source)
    for is_windows, expected in ((True, windows), (False, posix)):
        monkeypatch.setattr(_platform, "IS_WINDOWS", is_windows)
        call = apply_dialects(event, vocabulary.policy_call(event))
        assert call.name == expected
        assert call.arguments.items() >= arguments.items()


@pytest.mark.parametrize(
    "action",
    [*(f"POLICY_ACTION_{name}" for name in ("ALLOW", "UNSPECIFIED", "ASK", "DENY", "NEW")), ""],
)
async def test_the_claude_vocabulary_states_what_the_executors_own_gate_answers(
    action: str,
) -> None:
    async def evaluate(_phase: str, _data: dict[str, object]) -> SimpleNamespace:
        return SimpleNamespace(action=action, reason="why")

    cards: list[str] = []

    async def elicit(name: str, _arguments: dict[str, object]) -> bool:
        cards.append(name)
        return True

    executor = ClaudeSDKExecutor()
    assert await executor._evaluate_tool_call_policy("Bash", _LS) is None  # no evaluator
    executor._elicitation_handler = elicit  # type: ignore[assignment]
    executor._policy_evaluator = evaluate  # type: ignore[assignment]
    result = await executor._evaluate_tool_call_policy("Bash", _LS)
    answer = "ask" if cards else "allow" if result is None else "deny"

    port = BridgePort(SimpleNamespace(_policy_evaluator=evaluate))
    event = ToolCallEvent("claude-sdk", None, "Bash", None, _LS, None, "pre_tool_hook")
    assert (await port.pre_tool(event)).action == answer


@pytest.mark.parametrize(
    "executor_type,harness,cancels_turn",
    [
        (AcpExecutor, "acp", True),
        (ClaudeSDKExecutor, "claude-sdk", True),
        (CodexExecutor, "codex", True),
        (CopilotExecutor, "copilot", False),
    ],
)
def test_each_executor_has_its_vocabulary(
    executor_type: type[Executor], harness: str, cancels_turn: bool
) -> None:
    class Derived(executor_type):  # type: ignore[misc, valid-type]
        pass

    for cls in (executor_type, Derived):
        vocabulary = vocabulary_of(cls.__new__(cls))
        assert vocabulary is not None
        assert (vocabulary.harness, vocabulary.decline_cancels_turn) == (harness, cancels_turn)


@pytest.mark.parametrize(("windows", "policy_name"), [(False, "Bash"), (True, "PowerShell")])
async def test_a_denied_shell_call_is_blocked_under_the_host_shell_name(
    monkeypatch: pytest.MonkeyPatch, windows: bool, policy_name: str
) -> None:
    monkeypatch.setattr(_platform, "IS_WINDOWS", windows)
    owner = _Owner("POLICY_ACTION_DENY", "force push is catastrophic")

    output = await CodexPolicyGate(owner).decide(_pre_tool_use("Bash", _FORCE_PUSH))

    assert _decision(output) == ("deny", "force push is catastrophic")
    assert owner.calls == [("PHASE_TOOL_CALL", {"name": policy_name, "arguments": _FORCE_PUSH})]
