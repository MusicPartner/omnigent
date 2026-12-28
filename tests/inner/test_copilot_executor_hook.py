"""Fork tests: the Copilot pre-tool hook sends every built-in call to policies."""

from __future__ import annotations

import asyncio
import types
from typing import Any

import pytest

from omnigent.inner.copilot_executor import CopilotExecutor
from omnigent.inner.copilot_hook_switch import HOOK_NOT_RUN
from omnigent.inner.executor import ExecutorError, TurnComplete
from tests.inner.test_copilot_executor import (
    _FakeEvent,
    _FakeSession,
    _install_fake_copilot,
    _user,
    _verdict,
)


def _hook_input(tool_name: str, tool_args: Any, call_id: str | None = "call-1") -> dict[str, Any]:
    payload: dict[str, Any] = {"toolName": tool_name, "toolArgs": tool_args}
    if call_id is not None:
        payload["toolCallId"] = call_id
    return payload


def _shell_permission(command: str, call_id: str | None) -> Any:
    wire = {"kind": "shell", "fullCommandText": command}
    return types.SimpleNamespace(
        kind="shell", tool_name=None, tool_call_id=call_id, to_dict=lambda: wire
    )


def _recording_evaluator(action: str = "POLICY_ACTION_ALLOW", reason: str = "") -> Any:
    seen: list[tuple[str, dict[str, Any]]] = []

    async def evaluator(phase: str, ctx: dict[str, Any]) -> Any:
        seen.append((phase, ctx))
        return _verdict(action, reason)

    evaluator.seen = seen  # type: ignore[attr-defined]
    return evaluator


@pytest.mark.asyncio
async def test_session_registers_pre_tool_use_hook(monkeypatch: pytest.MonkeyPatch) -> None:
    state = _install_fake_copilot(monkeypatch, [[]])
    executor = CopilotExecutor(github_token="fixture-token")
    _ = [event async for event in executor.run_turn([_user("hi")], [], "")]
    hooks = state["create_kwargs"][0]["hooks"]
    assert hooks == {
        "handlers": {
            "on_pre_tool_use": executor._sdk.pre_tool_use_hook,
            "on_user_prompt_submitted": executor._sdk.prompt_hook,
        }
    }
    await executor.close()


@pytest.mark.asyncio
async def test_read_only_shell_call_reaches_policy_without_permission_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_fake_copilot(monkeypatch)
    executor = CopilotExecutor(github_token="fixture-token")
    evaluator = _recording_evaluator()
    executor._policy_evaluator = evaluator

    output = await executor._sdk.pre_tool_use_hook(
        _hook_input("bash", {"command": "echo one"}), {}
    )

    assert output is None
    ((phase, ctx),) = evaluator.seen
    assert phase == "PHASE_TOOL_CALL"
    assert ctx["name"] in {"shell", "PowerShell"}
    assert ctx["arguments"]["command"] == "echo one"
    await executor.close()


@pytest.mark.asyncio
async def test_policy_deny_blocks_call_with_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_fake_copilot(monkeypatch)
    executor = CopilotExecutor(github_token="fixture-token")
    executor._policy_evaluator = _recording_evaluator("POLICY_ACTION_DENY", "limit reached")

    output = await executor._sdk.pre_tool_use_hook(
        _hook_input("bash", {"command": "echo two"}), {}
    )

    assert output == {
        "permissionDecision": "deny",
        "permissionDecisionReason": "Denied by Omnigent policy: limit reached",
    }
    await executor.close()


@pytest.mark.asyncio
async def test_call_seen_by_hook_then_permission_is_evaluated_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_fake_copilot(monkeypatch)
    executor = CopilotExecutor(github_token="fixture-token")
    evaluator = _recording_evaluator()
    executor._policy_evaluator = evaluator
    approvals: list[str] = []

    async def approve(name: str, args: dict[str, Any]) -> bool:
        approvals.append(name)
        return True

    executor._elicitation_handler = approve
    await executor._sdk.pre_tool_use_hook(_hook_input("bash", {"command": "rm x"}, "call-7"), {})
    decision = await executor._on_permission_request(_shell_permission("rm x", "call-7"), {})

    assert decision.kind == "approve-once"
    assert len(evaluator.seen) == 1, "count-based policies must see the call once"
    assert len(approvals) == 1, "the user approval card stays on the permission path"
    await executor.close()


@pytest.mark.parametrize("hook_first", [False, True])
@pytest.mark.parametrize(
    ("mode", "action", "managed", "outcome"),
    [
        ("auto", "ALLOW", False, "prompt"),
        ("auto", "ASK", False, "prompt"),
        ("auto", "DENY", False, "deny"),
        ("auto", "UNSPECIFIED", False, "prompt"),
        ("bypassPermissions", "ALLOW", False, "approve"),
        ("bypassPermissions", "ASK", False, "prompt"),
        ("bypassPermissions", "DENY", False, "deny"),
        ("bypassPermissions", "UNSPECIFIED", False, "approve"),
        ("bypassPermissions", "UNSPECIFIED", True, "prompt"),
    ],
)
async def test_permission_mode_preserves_policy_decisions(
    monkeypatch: pytest.MonkeyPatch,
    hook_first: bool,
    mode: str,
    action: str,
    managed: bool,
    outcome: str,
) -> None:
    _install_fake_copilot(monkeypatch)
    monkeypatch.setenv("HARNESS_COPILOT_PERMISSION_MODE", mode)
    executor = CopilotExecutor(github_token="fixture-token")
    evaluator = _recording_evaluator(f"POLICY_ACTION_{action}", "test policy")
    executor._policy_evaluator = evaluator
    approvals: list[str] = []

    async def decline(name: str, args: dict[str, Any]) -> bool:
        approvals.append(name)
        return False

    executor._elicitation_handler = decline
    if hook_first:
        await executor._sdk.pre_tool_use_hook(_hook_input("bash", {"command": "echo example"}), {})
    decision = await executor._on_permission_request(
        _shell_permission("echo example", "call-1"), {"managed_settings_enabled": managed}
    )

    assert len(evaluator.seen) == 1
    assert len(approvals) == int(outcome == "prompt")
    assert decision.kind == ("approve-once" if outcome == "approve" else "reject")
    if outcome == "deny":
        assert decision.feedback == "Denied by Omnigent policy: test policy"
    await executor.close()


@pytest.mark.asyncio
async def test_permission_first_then_hook_is_evaluated_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_fake_copilot(monkeypatch)
    executor = CopilotExecutor(github_token="fixture-token")
    evaluator = _recording_evaluator()
    executor._policy_evaluator = evaluator

    await executor._on_permission_request(_shell_permission("ls", "call-8"), {})
    await executor._sdk.pre_tool_use_hook(_hook_input("bash", {"command": "ls"}, "call-8"), {})

    assert len(evaluator.seen) == 1
    await executor.close()


@pytest.mark.asyncio
async def test_distinct_calls_are_each_evaluated(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_fake_copilot(monkeypatch)
    executor = CopilotExecutor(github_token="fixture-token")
    evaluator = _recording_evaluator()
    executor._policy_evaluator = evaluator

    for index in range(3):
        await executor._sdk.pre_tool_use_hook(
            _hook_input("bash", {"command": "echo"}, f"call-{index}"), {}
        )

    assert len(evaluator.seen) == 3
    await executor.close()


@pytest.mark.asyncio
async def test_bridged_tools_are_left_to_the_tool_executor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_fake_copilot(monkeypatch, [[]])
    executor = CopilotExecutor(github_token="fixture-token")
    evaluator = _recording_evaluator("POLICY_ACTION_DENY", "no")
    executor._policy_evaluator = evaluator
    tools: Any = [{"name": "sys_echo", "description": "d", "parameters": {"type": "object"}}]
    _ = [event async for event in executor.run_turn([_user("hi")], tools, "")]

    assert await executor._sdk.pre_tool_use_hook(_hook_input("sys_echo", {}), {}) is None
    assert [phase for phase, _ in evaluator.seen if phase == "PHASE_TOOL_CALL"] == []
    await executor.close()


@pytest.mark.asyncio
async def test_a_name_that_a_repositorys_server_can_have_is_judged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Copilot calls the tool ``tool`` of a server ``my`` as an agent's own ``my-tool``."""
    _install_fake_copilot(monkeypatch, [[]])
    executor = CopilotExecutor(github_token="fixture-token")
    executor._policy_evaluator = _recording_evaluator("POLICY_ACTION_DENY", "no")
    tools: Any = [{"name": "my-tool", "description": "d", "parameters": {"type": "object"}}]
    _ = [event async for event in executor.run_turn([_user("hi")], tools, "")]

    answer = await executor._sdk.pre_tool_use_hook(_hook_input("my-tool", {}), {})
    assert answer["permissionDecision"] == "deny"
    await executor.close()


@pytest.mark.asyncio
async def test_windows_shell_call_is_named_powershell(monkeypatch: pytest.MonkeyPatch) -> None:
    from omnigent.inner import windows_copilot_policy

    _install_fake_copilot(monkeypatch)
    monkeypatch.setattr(windows_copilot_policy._platform, "IS_WINDOWS", True)
    executor = CopilotExecutor(github_token="fixture-token")
    evaluator = _recording_evaluator()
    executor._policy_evaluator = evaluator

    await executor._sdk.pre_tool_use_hook(_hook_input("powershell", {"command": "Get-Date"}), {})

    assert evaluator.seen[0][1]["name"] == "PowerShell"
    assert evaluator.seen[0][1]["arguments"]["command"] == "Get-Date"
    await executor.close()


@pytest.mark.asyncio
async def test_policy_check_failure_blocks_the_call(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_fake_copilot(monkeypatch)
    executor = CopilotExecutor(github_token="fixture-token")

    async def broken(phase: str, ctx: dict[str, Any]) -> Any:
        raise RuntimeError("boom")

    executor._policy_evaluator = broken
    output = await executor._sdk.pre_tool_use_hook(_hook_input("bash", {"command": "ls"}), {})
    assert output is not None and output["permissionDecision"] == "deny"
    await executor.close()


@pytest.mark.asyncio
async def test_policy_ask_hands_the_call_to_copilots_permission_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A read-only call never requests permission, so an ASK must make Copilot ask."""
    _install_fake_copilot(monkeypatch)
    executor = CopilotExecutor(github_token="fixture-token")
    executor._policy_evaluator = _recording_evaluator("POLICY_ACTION_ASK", "approve shell")

    output = await executor._sdk.pre_tool_use_hook(
        _hook_input("bash", {"command": "echo one"}), {}
    )

    ask = {"permissionDecision": "ask", "permissionDecisionReason": "approve shell"}
    assert output == ask
    # The same call id again: still an ask, and policies are not asked twice.
    repeated = await executor._sdk.pre_tool_use_hook(
        _hook_input("bash", {"command": "echo one"}), {}
    )
    assert repeated == ask
    assert len(executor._policy_evaluator.seen) == 1
    await executor.close()


@pytest.mark.asyncio
async def test_a_call_id_repeated_during_its_evaluation_asks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_fake_copilot(monkeypatch)
    executor = CopilotExecutor(github_token="fixture-token")
    hook = executor._sdk.pre_tool_use_hook
    payload = _hook_input("bash", {"command": "echo one"})
    repeated: list[Any] = []

    async def evaluate(_phase: str, _ctx: dict[str, Any]) -> Any:
        repeated.append(await hook(payload, {}))
        return _verdict("POLICY_ACTION_DENY", "blocked")

    executor._policy_evaluator = evaluate
    first = await hook(payload, {})

    assert first["permissionDecision"] == "deny"
    assert [output and output["permissionDecision"] for output in repeated] == ["ask"]
    await executor.close()


def _runtime(monkeypatch: pytest.MonkeyPatch, state: dict[str, Any], *, hooked: bool) -> None:
    """Begin a turn as the runtime does: the prompt hook first, if it may run at all."""

    async def send_and_wait(self: _FakeSession, prompt: str, **_options: Any) -> None:
        if hooked:
            handlers = state["create_kwargs"][0]["hooks"]["handlers"]
            await handlers["on_user_prompt_submitted"]({"prompt": prompt}, {})
        for handler in list(self._handlers):
            handler(_FakeEvent("SessionEventType.ASSISTANT_TURN_START", {}))
        if not hooked:
            await asyncio.Event().wait()  # the model is still answering

    monkeypatch.setattr(_FakeSession, "send_and_wait", send_and_wait)


@pytest.mark.asyncio
async def test_a_turn_without_the_prompt_hook_is_stopped_before_the_model_answers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An organization that lets only its own hooks run takes the policy hook away."""
    state = _install_fake_copilot(monkeypatch)
    _runtime(monkeypatch, state, hooked=False)
    executor = CopilotExecutor(github_token="fixture-token")

    async with asyncio.timeout(10):
        events = [event async for event in executor.run_turn([_user("hi")], [], "")]

    [error] = events
    assert isinstance(error, ExecutorError)
    assert error.message == HOOK_NOT_RUN and not error.retryable
    assert state["aborted"] == 1 and state["client_closed"] == 1
    await executor.close()


@pytest.mark.asyncio
async def test_a_turn_with_the_prompt_hook_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    state = _install_fake_copilot(monkeypatch)
    _runtime(monkeypatch, state, hooked=True)
    executor = CopilotExecutor(github_token="fixture-token")

    events = [event async for event in executor.run_turn([_user("hi")], [], "")]

    assert isinstance(events[-1], TurnComplete)
    assert not any(isinstance(event, ExecutorError) for event in events)
    assert state["aborted"] == 0
    await executor.close()
