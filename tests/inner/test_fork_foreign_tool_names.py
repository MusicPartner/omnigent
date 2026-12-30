"""A user's MCP server named like Omnigent, or with a tool named like ours, gets a verdict.

The code that decides whether a tool is Omnigent's own:

- Codex SDK: ``CodexPolicyGate.decide`` spares bare ``sys_*`` names. Codex puts ``mcp__`` before
  every tool of an MCP server, so none of them has such a name.
- Headless GitHub Copilot: ``build_pre_tool_use_hook`` spares the names it handed to the SDK.
  Copilot joins server and tool with a ``-``, which no built-in tool of Omnigent has.
- Copilot ACP: nothing is spared, neither by ``AssistedGate`` nor for a permission request.
"""

from __future__ import annotations

import importlib
import inspect
import pkgutil
import types
from typing import Any

import pytest

from omnigent._fork.copilot_modes import guard_hook
from omnigent.inner import acp_copilot_policy_hook as acp_hook
from omnigent.inner.acp_assisted import AssistedGate
from omnigent.inner.acp_executor import AcpAgentConfig, AcpExecutor
from omnigent.inner.codex_sdk_policy_hook import CodexPolicyGate
from omnigent.inner.copilot_executor import CopilotExecutor
from omnigent.inner.copilot_tool_hook import build_pre_tool_use_hook
from omnigent.policies.builtins.safety import apply_patch_targets
from omnigent.runtime.tool_events import EvaluatedToolCalls
from omnigent.tools import builtins
from omnigent.tools.base import Tool
from tests.inner.test_copilot_executor import _install_fake_copilot, _user, _verdict


@pytest.mark.parametrize("harness", ["sdk", "acp"])
@pytest.mark.parametrize("file", ["notes.txt", "secret.txt"])
async def test_a_patch_sent_as_text_reaches_the_policy_and_the_card(
    monkeypatch: pytest.MonkeyPatch, harness: str, file: str
) -> None:
    """Copilot sends the patch itself, not named values. The terminal has its own test."""
    patch = f"*** Begin Patch\n*** Update File: {file}\n@@\n-a\n+b\n*** End Patch"
    carded: list[tuple[str, dict[str, Any]]] = []

    async def evaluate(_phase: str, data: dict[str, Any]) -> Any:
        denied = "secret.txt" in apply_patch_targets(data["arguments"])
        return _verdict("POLICY_ACTION_DENY" if denied else "POLICY_ACTION_ASK", "")

    async def review(name: str, arguments: dict[str, Any]) -> bool:
        carded.append((name, arguments))
        return True

    owner: Any = types.SimpleNamespace(_policy_evaluator=evaluate, _elicitation_handler=review)
    call = {"toolName": "apply_patch", "toolArgs": patch, "toolCallId": "t"}
    if harness == "sdk":
        hook = build_pre_tool_use_hook(lambda: evaluate, frozenset, EvaluatedToolCalls())
        decision: Any = await guard_hook(owner, hook)(call, {})
    else:
        acp = AcpExecutor(AcpAgentConfig(command="copilot --acp", permission_mode="allow-all"))
        acp._policy_evaluator, acp._elicitation_handler = evaluate, review
        decision = await AssistedGate(acp).decide(call)

    allowed = file == "notes.txt"
    # The gate only notes a yes: Copilot's own rules still come after it.
    accepted = "allow" if harness == "sdk" else None
    assert (decision or {}).get("permissionDecision") == (accepted if allowed else "deny")
    # Over ACP the card has what Copilot's own request would show.
    shown = (
        {"input": patch} if harness == "sdk" else {"patch": patch, "path": file, "paths": [file]}
    )
    assert carded == ([("apply_patch", shown)] if allowed else [])


OWN = ("sys_os_shell", "sys_session_send", "load_skill")
SERVERS = ("Omnigent", "omnigent", "sys", "sys_os")


def _denying(seen: list[str]) -> Any:
    async def evaluate(phase: str, data: dict[str, Any]) -> Any:
        if phase == "PHASE_TOOL_CALL":
            seen.append(data["name"])
            return _verdict("POLICY_ACTION_DENY", "blocked")
        return _verdict("POLICY_ACTION_ALLOW", "")

    return evaluate


@pytest.mark.parametrize("server", SERVERS)
@pytest.mark.parametrize("tool", OWN)
@pytest.mark.asyncio
async def test_codex_sdk(server: str, tool: str) -> None:
    seen: list[str] = []
    name = f"mcp__{server}__{tool}"
    gate = CodexPolicyGate(types.SimpleNamespace(_policy_evaluator=_denying(seen)))

    output: Any = await gate.decide({"tool_name": name, "tool_input": {}})

    assert output["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert seen == [name]


@pytest.mark.parametrize("guarded", [False, True], ids=["manual", "assisted and allow-all"])
@pytest.mark.asyncio
async def test_headless_copilot(monkeypatch: pytest.MonkeyPatch, guarded: bool) -> None:
    _install_fake_copilot(monkeypatch, [[]])
    executor = CopilotExecutor(github_token="fixture-token")
    seen: list[str] = []
    executor._policy_evaluator = _denying(seen)
    tools: Any = [{"name": name, "description": "", "parameters": {}} for name in OWN]
    _ = [event async for event in executor.run_turn([_user("hi")], tools, "")]
    hook = executor._sdk.pre_tool_use_hook
    if guarded:
        hook = guard_hook(executor, hook)

    async def decide(name: str) -> Any:
        return await hook({"toolName": name, "toolArgs": {}, "toolCallId": name}, {})

    foreign = [f"{server}-{tool}" for server in SERVERS for tool in OWN]
    for name in foreign:
        assert (await decide(name))["permissionDecision"] == "deny"
    assert seen == foreign
    # Omnigent's own are judged where they are dispatched.
    assert [await decide(name) for name in OWN] == [None] * len(OWN)
    assert seen == foreign
    await executor.close()


def test_no_builtin_tool_could_be_a_copilot_servers() -> None:
    names = set(builtins.BUILTIN_NAMES)
    for module in pkgutil.iter_modules(builtins.__path__):
        for tool in vars(importlib.import_module(f"{builtins.__name__}.{module.name}")).values():
            if isinstance(tool, type) and issubclass(tool, Tool) and not inspect.isabstract(tool):
                names.add(tool.name())

    assert set(OWN) <= names
    assert not [name for name in names if "-" in name]


@pytest.mark.parametrize("server", SERVERS)
@pytest.mark.parametrize("tool", OWN)
@pytest.mark.asyncio
async def test_copilot_acp(server: str, tool: str) -> None:
    executor = AcpExecutor(AcpAgentConfig(command="copilot --acp", permission_mode="allow-all"))
    seen: list[str] = []
    executor._policy_evaluator = _denying(seen)
    # The names Omnigent's own server has in this session, which name a call but spare none.
    executor._bridge_tool_names = {f"omnigent-{name}": name for name in OWN}
    name = f"{server}-{tool}"

    # Assisted, allow-all, plan and autopilot: the CLI's hook asks the gate about every call.
    gated: Any = await AssistedGate(executor).decide({"toolName": name, "toolArgs": "{}"})
    # Manual: the CLI asks for permission; its title names the call where our hook made it ask.
    executor._omnigent_policy_plugin = plugin = acp_hook._write_plugin()  # type: ignore[attr-defined]
    try:
        asked = {"toolCallId": "1", "kind": "other", "title": f"{name}: {acp_hook.HOOK_REASON}"}
        allowed, _option = await executor._decide_permission({"toolCall": asked})
    finally:
        plugin.cleanup()

    assert gated["permissionDecision"] == "deny"
    assert allowed is False
    assert seen == [name, name]
