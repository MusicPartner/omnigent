"""Copilot SDK permission and execution modes: applied, read back, and never past policy."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from copilot.rpc import ModeSetRequest
from copilot.session_events import PermissionMode, SessionMode

from omnigent._fork import copilot_modes as modes
from omnigent.inner.copilot_executor import CopilotExecutor
from tests.inner.test_copilot_executor import _install_fake_copilot, _user
from tests.inner.test_copilot_executor_hook import (
    _hook_input,
    _recording_evaluator,
    _shell_permission,
)


def runtime(permission: str = "manual", execution: str = "interactive", lifts_to: str = ""):
    """A session whose runtime reports *permission* and *execution*; autopilot may lift it."""
    state = {"permission": permission, "execution": SessionMode(execution)}

    async def set_mode(request: ModeSetRequest) -> None:
        state["execution"] = request.mode
        if lifts_to and request.mode is SessionMode.AUTOPILOT:
            state["permission"] = lifts_to

    rpc = SimpleNamespace(
        permissions=SimpleNamespace(
            get_mode=AsyncMock(
                side_effect=lambda: SimpleNamespace(mode=PermissionMode(state["permission"]))
            )
        ),
        mode=SimpleNamespace(
            set=AsyncMock(side_effect=set_mode),
            get=AsyncMock(side_effect=lambda: state["execution"]),
        ),
    )
    return SimpleNamespace(rpc=rpc, permission_mode_result=None)


def holder(permission: str) -> SimpleNamespace:
    return SimpleNamespace(_permission_mode=permission)


@pytest.fixture
def enrolled(monkeypatch: pytest.MonkeyPatch):
    def enroll(execution: str | None) -> None:
        if execution is None:
            monkeypatch.delenv(modes.EXECUTION_ENV, raising=False)
        else:
            monkeypatch.setenv(modes.EXECUTION_ENV, execution)

    return enroll


@pytest.mark.parametrize(
    "requested,applied,message",
    [
        ("manual", "manual", None),
        ("assisted", "assisted", None),
        ("allow-all", "allow-all", None),
        ("allow-all", "manual", "applied the manual permission mode, not allow-all"),
        ("assisted", "manual", "applied the manual permission mode, not assisted"),
    ],
)
async def test_permission_mode_is_read_back(
    requested: str, applied: str, message: str | None, enrolled
) -> None:
    enrolled(None)
    session = runtime(applied)
    if message:
        with pytest.raises(RuntimeError, match=message):
            await modes.verify_session_modes(holder(requested), session)
    else:
        await modes.verify_session_modes(holder(requested), session)
    session.rpc.mode.set.assert_not_awaited()


async def test_refusal_reason_is_reported(enrolled) -> None:
    enrolled(None)
    session = runtime("manual")
    session.permission_mode_result = SimpleNamespace(reason="managed_policy")
    with pytest.raises(RuntimeError, match="managed_policy"):
        await modes.verify_session_modes(holder("allow-all"), session)


@pytest.mark.parametrize("permission", ["bypassPermissions", ""])
async def test_session_outside_the_modes_makes_no_calls(permission: str, enrolled) -> None:
    enrolled(None)
    session = runtime()
    await modes.verify_session_modes(holder(permission), session)
    session.rpc.permissions.get_mode.assert_not_awaited()
    session.rpc.mode.set.assert_not_awaited()


@pytest.mark.parametrize("execution", ["agent", "plan", "autopilot"])
async def test_execution_mode_is_set_and_permissions_read_again(execution: str, enrolled) -> None:
    enrolled(execution)
    session = runtime("assisted")
    await modes.verify_session_modes(holder("assisted"), session)
    wanted = SessionMode({"agent": "interactive"}.get(execution, execution))
    session.rpc.mode.set.assert_awaited_once_with(ModeSetRequest(mode=wanted))
    assert session.rpc.permissions.get_mode.await_count == 2


async def test_autopilot_that_lifts_the_permissions_stops(enrolled) -> None:
    enrolled("autopilot")
    with pytest.raises(RuntimeError, match="applied the allow-all permission mode, not manual"):
        await modes.verify_session_modes(holder("manual"), runtime("manual", lifts_to="allow-all"))


async def test_unconfirmed_execution_mode_stops(enrolled) -> None:
    enrolled("plan")
    session = runtime("manual")
    session.rpc.mode.set = AsyncMock()
    with pytest.raises(RuntimeError, match="did not apply the plan execution mode"):
        await modes.verify_session_modes(holder("manual"), session)


@pytest.mark.parametrize("value", ["", "yolo", "Plan"])
def test_unknown_execution_value_is_not_enrolment(value: str, monkeypatch) -> None:
    monkeypatch.setenv(modes.EXECUTION_ENV, value)
    assert modes.execution_mode() is None


def options() -> dict:
    return {
        "permissions": {"on_request": object()},
        "hooks": {"handlers": {"on_pre_tool_use": AsyncMock()}},
        "interaction": {},
    }


@pytest.mark.parametrize(
    "permission,expected",
    [
        ("manual", "manual"),
        ("assisted", "assisted"),
        ("allow-all", "allow-all"),
        ("bypassPermissions", None),
    ],
)
def test_session_options_carry_the_permission_mode(
    permission: str, expected: str | None, enrolled, tmp_path
) -> None:
    enrolled(None)
    built = options()
    original = built["hooks"]["handlers"]["on_pre_tool_use"]
    modes.apply_session_options(holder(permission), built, str(tmp_path))
    assert built["permissions"].get("mode") == expected
    # Only allow-all gets a guarded hook; plan exit and profiles need enrolment.
    assert (built["hooks"]["handlers"]["on_pre_tool_use"] is not original) == (
        permission == "allow-all"
    )
    assert built["interaction"] == {} and "agents" not in built


def test_enrolled_session_gets_plan_exit_and_existing_profiles(enrolled, tmp_path) -> None:
    enrolled("plan")
    built = options()
    modes.apply_session_options(holder("manual"), built, str(tmp_path))
    assert "on_exit_plan_mode_request" in built["interaction"] and "agents" not in built
    profiles = tmp_path / ".github" / "agents"
    profiles.mkdir(parents=True)
    modes.apply_session_options(holder("manual"), built, str(tmp_path))
    assert built["agents"] == {"directories": [str(profiles)]}


def guarded(action: str, reviewer) -> tuple:
    hook = modes.guard_allow_all(
        SimpleNamespace(_elicitation_handler=reviewer),
        AsyncMock(
            return_value={"permissionDecision": "ask", "permissionDecisionReason": "why"}
            if action == "ask"
            else None
            if action == "allow"
            else {"permissionDecision": "deny", "permissionDecisionReason": "no"}
        ),
    )
    return hook, {"toolName": "bash", "toolArgs": {"command": "pwd"}}


@pytest.mark.parametrize(
    "action,reviewer,expected",
    [
        ("ask", AsyncMock(return_value=True), None),
        ("ask", AsyncMock(return_value=False), "deny"),
        ("ask", None, "deny"),
        ("allow", AsyncMock(return_value=True), None),
        ("deny", AsyncMock(return_value=True), "deny"),
    ],
)
async def test_allow_all_hook_asks_the_card_or_denies(action: str, reviewer, expected) -> None:
    hook, payload = guarded(action, reviewer)
    decision = await hook(payload, {})
    assert (decision or {}).get("permissionDecision") == expected
    if reviewer is not None:
        assert reviewer.await_count == (action == "ask")


async def test_parallel_allow_all_cards_are_answered_independently() -> None:
    answers = {"first": True, "second": False}

    async def reviewer(_name: str, arguments: dict) -> bool:
        await asyncio.sleep(0)
        return answers[arguments["command"]]

    hook, _ = guarded("ask", reviewer)
    calls = (hook({"toolName": "bash", "toolArgs": {"command": c}}, {}) for c in answers)
    decisions = await asyncio.gather(*calls)
    assert [(d or {}).get("permissionDecision") for d in decisions] == [None, "deny"]


@pytest.mark.parametrize(
    "approves,actions,expected",
    [
        (True, ["exit_only", "autopilot"], {"approved": True, "selectedAction": "exit_only"}),
        (False, ["exit_only"], {"approved": False, "feedback": "The plan was not approved."}),
        (
            True,
            ["autopilot"],
            {"approved": False, "feedback": "The plan could not be approved here."},
        ),
    ],
)
async def test_plan_exit_asks_and_never_picks_autopilot(
    approves: bool, actions: list[str], expected: dict
) -> None:
    executor = SimpleNamespace(_elicitation_handler=AsyncMock(return_value=approves))
    request = {"summary": "s", "actions": actions, "recommendedAction": "autopilot"}
    assert await modes.plan_exit_handler(executor)(request, {}) == expected


async def test_plan_exit_without_a_user_is_refused() -> None:
    request = {"summary": "s", "actions": ["exit_only"], "recommendedAction": "exit_only"}
    result = await modes.plan_exit_handler(SimpleNamespace(_elicitation_handler=None))(request, {})
    assert result["approved"] is False


@pytest.mark.parametrize("mode", ["", "manual", "assisted", "allow-all"])
async def test_policy_ask_without_a_card_is_rejected_in_every_mode(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    _install_fake_copilot(monkeypatch)
    monkeypatch.setenv("HARNESS_COPILOT_PERMISSION_MODE", mode)
    executor = CopilotExecutor()
    executor._policy_evaluator = _recording_evaluator("POLICY_ACTION_ASK", "needs approval")
    result = await executor._on_permission_request(_shell_permission("pwd", "call-1"), {})
    assert result.kind == "reject"


async def test_allow_all_request_without_a_card_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_fake_copilot(monkeypatch)
    monkeypatch.setenv("HARNESS_COPILOT_PERMISSION_MODE", "allow-all")
    executor = CopilotExecutor()
    executor._policy_evaluator = _recording_evaluator()
    result = await executor._on_permission_request(_shell_permission("pwd", "call-1"), {})
    assert result.kind == "reject"


async def test_allow_all_session_is_created_checked_and_guarded(
    monkeypatch: pytest.MonkeyPatch, enrolled
) -> None:
    enrolled(None)
    state = _install_fake_copilot(monkeypatch, [[]])
    fake_session = runtime("allow-all")
    monkeypatch.setattr(
        "tests.inner.test_copilot_executor._FakeSession.rpc",
        fake_session.rpc,
        raising=False,
    )
    monkeypatch.setenv("HARNESS_COPILOT_PERMISSION_MODE", "allow-all")
    executor = CopilotExecutor(github_token="fixture-token")
    try:
        events = [event async for event in executor.run_turn([_user("hi")], [], "")]
        assert not [e for e in events if type(e).__name__ == "ExecutorError"]
        created = state["create_kwargs"][0]
        assert created["permissions"]["mode"] == "allow-all"
        fake_session.rpc.permissions.get_mode.assert_awaited()
        executor._policy_evaluator = _recording_evaluator("POLICY_ACTION_ASK", "needs approval")
        hook = created["hooks"]["handlers"]["on_pre_tool_use"]
        # No reviewer is connected, so the ask is denied instead of auto-approved.
        denied = await hook(_hook_input("bash", {"command": "pwd"}), {})
        assert denied["permissionDecision"] == "deny"
    finally:
        await executor.close()


async def test_session_that_did_not_get_allow_all_fails_to_start(
    monkeypatch: pytest.MonkeyPatch, enrolled
) -> None:
    enrolled(None)
    _install_fake_copilot(monkeypatch, [[]])
    monkeypatch.setattr(
        "tests.inner.test_copilot_executor._FakeSession.rpc",
        runtime("manual").rpc,
        raising=False,
    )
    monkeypatch.setenv("HARNESS_COPILOT_PERMISSION_MODE", "allow-all")
    executor = CopilotExecutor(github_token="fixture-token")
    try:
        events = [event async for event in executor.run_turn([_user("hi")], [], "")]
        assert any("applied the manual permission mode" in str(e) for e in events)
    finally:
        await executor.close()
