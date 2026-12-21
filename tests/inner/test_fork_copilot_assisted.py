"""Copilot runtime permission modes and host policy boundaries."""

import asyncio
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from copilot import rpc as real_rpc

from omnigent.inner.copilot_executor import CopilotExecutor
from tests.inner.test_copilot_executor import _install_fake_copilot, _user
from tests.inner.test_copilot_executor_hook import (
    _hook_input,
    _recording_evaluator,
    _shell_permission,
)


@pytest.mark.parametrize("mode", ["manual", "assisted", "allow-all"])
async def test_runtime_mode_and_escalation(monkeypatch: pytest.MonkeyPatch, mode: str) -> None:
    state = _install_fake_copilot(monkeypatch, [[]])
    monkeypatch.setenv("HARNESS_COPILOT_PERMISSION_MODE", mode)
    executor = CopilotExecutor(github_token="fixture-token")
    try:
        _ = [event async for event in executor.run_turn([_user("hi")], [], "")]
        options = state["create_kwargs"][0]
        permissions = options["permissions"]
        assert permissions["mode"] == mode
        executor._policy_evaluator = _recording_evaluator()
        card = AsyncMock(return_value=False)
        executor._elicitation_handler = card
        hook = options["hooks"]["handlers"]["on_pre_tool_use"]
        assert await hook(_hook_input("bash", {"command": "pwd"}), {}) is None
        result = await permissions["on_request"](_shell_permission("pwd", "call-1"), {})
        card.assert_awaited_once()
        assert result.kind == "reject"
    finally:
        await executor.close()


@pytest.mark.parametrize("mode", ["manual", "assisted"])
async def test_denial_stops_both_paths(monkeypatch: pytest.MonkeyPatch, mode: str) -> None:
    _install_fake_copilot(monkeypatch)
    monkeypatch.setenv("HARNESS_COPILOT_PERMISSION_MODE", mode)
    executor = CopilotExecutor()
    evaluator = _recording_evaluator("POLICY_ACTION_DENY", "review required")
    executor._policy_evaluator = evaluator
    card = AsyncMock(return_value=True)
    executor._elicitation_handler = card
    request = _shell_permission("pwd", "call-1")
    result = await executor._on_permission_request(request, {})
    assert result.kind == "reject"
    assert "review required" in result.feedback
    output = await executor._pre_tool_use_hook(_hook_input("bash", {"command": "pwd"}), {})
    assert output == {"permissionDecision": "deny", "permissionDecisionReason": result.feedback}
    card.assert_not_awaited()
    assert len(evaluator.seen) == 1


@pytest.mark.parametrize("managed", [True, False])
async def test_assisted_escalation_without_ui(
    monkeypatch: pytest.MonkeyPatch, managed: bool
) -> None:
    _install_fake_copilot(monkeypatch)
    monkeypatch.setenv("HARNESS_COPILOT_PERMISSION_MODE", "assisted")
    executor = CopilotExecutor()
    executor._policy_evaluator = _recording_evaluator()
    request = _shell_permission("pwd", "call-1")
    request.managed_approval_required = managed
    result = await executor._on_permission_request(request, {})
    assert result.kind == "reject"
    if managed:
        assert result.feedback == "Managed approval required"


@pytest.mark.parametrize(
    "mode,approved,expected",
    [("allow-all", True, None), ("allow-all", False, "deny"), ("manual", True, "ask")],
)
async def test_policy_ask_still_asks_in_every_mode(
    monkeypatch: pytest.MonkeyPatch, mode: str, approved: bool, expected: str | None
) -> None:
    state = _install_fake_copilot(monkeypatch, [[]])
    monkeypatch.setenv("HARNESS_COPILOT_PERMISSION_MODE", mode)
    executor = CopilotExecutor(github_token="fixture-token")
    try:
        _ = [event async for event in executor.run_turn([_user("hi")], [], "")]
        executor._policy_evaluator = _recording_evaluator("POLICY_ACTION_ASK", "needs approval")
        card = AsyncMock(return_value=approved)
        executor._elicitation_handler = card
        hook = state["create_kwargs"][0]["hooks"]["handlers"]["on_pre_tool_use"]
        output = await hook(_hook_input("bash", {"command": "pwd"}), {})
        assert (output or {}).get("permissionDecision") == expected
        assert card.await_count == (mode == "allow-all")
    finally:
        await executor.close()


REAL_RPC = (
    "PermissionDecisionApproveForSession",
    "PermissionDecisionApproveForSessionApprovalCommands",
    "PermissionDecisionApproveForSessionApprovalRead",
    "PermissionDecisionApproveForSessionApprovalWrite",
)


def _prompt(kind: str, can_offer: bool = True) -> SimpleNamespace:
    return SimpleNamespace(
        kind=kind, can_offer_session_approval=can_offer, command_identifiers=["git status"]
    )


@pytest.mark.parametrize(
    "kind,can_offer,answer,expected",
    [
        ("commands", True, "Approve for this session", "approve-for-session"),
        ("write", True, "Approve for this session", "approve-for-session"),
        ("commands", True, "Approve once", "approve-once"),
        ("commands", True, "Reject", "reject"),
        ("commands", True, None, "reject"),
        ("mcp", True, "Approve for this session", None),
        ("commands", False, "Approve for this session", None),
    ],
)
async def test_card_offers_session_approval_when_copilot_can_remember_it(
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    can_offer: bool,
    answer: str | None,
    expected: str | None,
) -> None:
    _install_fake_copilot(monkeypatch, [[]])
    for name in REAL_RPC:
        monkeypatch.setattr(
            sys.modules["copilot.rpc"], name, getattr(real_rpc, name), raising=False
        )
    executor = CopilotExecutor(github_token="fixture-token")
    try:
        executor._elicitation_handler = AsyncMock(return_value=True)
        executor._elicitation_choice_handler = AsyncMock(return_value=answer)
        invocation = {"prompt_request": _prompt(kind, can_offer)}
        result = await executor._decide_permission(
            _shell_permission("git status", "call-9"), invocation, "bash", {}
        )
        offered = executor._elicitation_choice_handler.await_count
        if expected is None:
            assert offered == 0 and result.kind == "approve-once"
            return
        assert offered == 1 and result.kind == expected
        if expected == "approve-for-session":
            assert result.approval.kind == ("commands" if kind == "commands" else kind)
    finally:
        await executor.close()


async def test_sub_agent_approvals_name_the_agent_and_queue(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = _install_fake_copilot(monkeypatch, [[]])
    executor = CopilotExecutor(github_token="fixture-token")
    try:
        _ = [event async for event in executor.run_turn([_user("hi")], [], "")]
        executor._policy_evaluator = _recording_evaluator()
        hook = state["create_kwargs"][0]["hooks"]["handlers"]["on_pre_tool_use"]
        await hook(
            {**_hook_input("bash", {"command": "ls"}, "call-a"), "agentType": "explore"}, {}
        )
        await hook(_hook_input("bash", {"command": "pwd"}, "call-b"), {})
        running = 0
        overlap = 0
        names = []

        async def card(name: str, args: dict) -> bool:
            nonlocal running, overlap
            running += 1
            overlap = max(overlap, running)
            names.append(name)
            await asyncio.sleep(0.01)
            running -= 1
            return True

        executor._elicitation_handler = card
        permissions = state["create_kwargs"][0]["permissions"]["on_request"]
        await asyncio.gather(
            permissions(_shell_permission("ls", "call-a"), {}),
            permissions(_shell_permission("pwd", "call-b"), {}),
        )
        assert overlap == 1
        assert len(names) == 2
        assert [n.endswith("(asked by sub-agent explore)") for n in names].count(True) == 1
    finally:
        await executor.close()
