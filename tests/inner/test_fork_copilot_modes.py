"""Copilot execution modes reach both harnesses and fail closed without confirmation."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from copilot.rpc import ModeSetRequest
from copilot.session_events import PermissionMode, SessionMode

from omnigent._fork import copilot_modes as modes
from omnigent.inner.executor import ExecutorConfig

ACP_URL = modes.ACP_MODE_PREFIX


def turn(mode: str | None) -> ExecutorConfig:
    return ExecutorConfig(extra={"execution_mode": mode} if mode else {})


@pytest.mark.parametrize("mode", ["agent", "plan", "autopilot"])
async def test_sdk_mode_is_set_once_and_verified(mode: str) -> None:
    wanted = SessionMode({"agent": "interactive"}.get(mode, mode))
    rpc = SimpleNamespace(
        mode=SimpleNamespace(set=AsyncMock(), get=AsyncMock(return_value=wanted))
    )
    state = SimpleNamespace(session=SimpleNamespace(rpc=rpc), execution_mode=None)
    await modes.apply_sdk_mode(state, turn(mode))
    await modes.apply_sdk_mode(state, turn(mode))
    rpc.mode.set.assert_awaited_once_with(ModeSetRequest(mode=wanted))
    assert state.execution_mode == mode


@pytest.mark.parametrize("config", [None, turn(None), turn("yolo")])
async def test_sdk_without_a_valid_mode_does_nothing(config: ExecutorConfig | None) -> None:
    state = SimpleNamespace(session=None, execution_mode=None)
    await modes.apply_sdk_mode(state, config)
    assert state.execution_mode is None


async def test_sdk_unconfirmed_mode_raises() -> None:
    rpc = SimpleNamespace(
        mode=SimpleNamespace(set=AsyncMock(), get=AsyncMock(return_value=SessionMode.INTERACTIVE))
    )
    state = SimpleNamespace(session=SimpleNamespace(rpc=rpc), execution_mode=None)
    with pytest.raises(RuntimeError, match="did not confirm the plan"):
        await modes.apply_sdk_mode(state, turn("plan"))
    assert state.execution_mode is None


def acp_reply(current: str) -> dict:
    return {"result": {"configOptions": [{"id": "mode", "currentValue": f"{ACP_URL}{current}"}]}}


@pytest.mark.parametrize("mode", ["agent", "plan", "autopilot"])
async def test_acp_mode_is_set_once_and_verified(mode: str) -> None:
    executor = SimpleNamespace(
        _rpc=AsyncMock(return_value=acp_reply(mode)), _note_config_options=lambda _: None
    )
    state = SimpleNamespace(execution_mode=None)
    await modes.apply_acp_mode(executor, state, "s", turn(mode))
    await modes.apply_acp_mode(executor, state, "s", turn(mode))
    executor._rpc.assert_awaited_once_with(
        "session/set_config_option",
        {"sessionId": "s", "configId": "mode", "value": f"{ACP_URL}{mode}"},
    )
    assert state.execution_mode == mode


@pytest.mark.parametrize(
    "reply,message",
    [
        (acp_reply("agent"), "did not confirm the plan"),
        ({"error": {"message": "unknown value"}}, "unknown value"),
        ({"result": {}}, "did not confirm the plan"),
    ],
)
async def test_acp_unconfirmed_mode_raises(reply: dict, message: str) -> None:
    executor = SimpleNamespace(
        _rpc=AsyncMock(return_value=reply), _note_config_options=lambda _: None
    )
    state = SimpleNamespace(execution_mode=None)
    with pytest.raises(RuntimeError, match=message):
        await modes.apply_acp_mode(executor, state, "s", turn("plan"))
    assert state.execution_mode is None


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
    executor = SimpleNamespace(_elicitation_handler=None)
    request = {"summary": "s", "actions": ["exit_only"], "recommendedAction": "exit_only"}
    result = await modes.plan_exit_handler(executor)(request, {})
    assert result["approved"] is False


def reported(mode: str, success: bool = True, reason: str | None = None) -> SimpleNamespace:
    result = SimpleNamespace(mode=PermissionMode(mode), success=success, reason=reason)
    return SimpleNamespace(permission_mode_result=result)


@pytest.mark.parametrize(
    "session,requested,message",
    [
        (reported("manual"), "allow-all", "reported manual"),
        (reported("manual", False, "managed_policy"), "allow-all", "managed_policy"),
        (reported("assisted"), "assisted", None),
        (SimpleNamespace(permission_mode_result=None), "", None),
    ],
)
def test_permission_result_is_authoritative(
    session: SimpleNamespace, requested: str, message: str | None
) -> None:
    if message:
        with pytest.raises(RuntimeError, match=message):
            modes.check_permission_result(session, requested, {})
    else:
        modes.check_permission_result(session, requested, {})


def test_session_start_logs_mode_and_directories(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level("INFO", logger=modes.logger.name)
    options = {"working_directory": "repo", "filesystem": {"additional_directories": ["extra"]}}
    modes.check_permission_result(reported("assisted"), "assisted", options)
    assert "permission mode=assisted, working directory=repo" in caplog.text
    assert "additional directories=['extra']" in caplog.text


def test_agent_profiles_are_passed_only_when_the_repository_has_them(tmp_path) -> None:
    assert modes.agent_profile_options(str(tmp_path)) == {}
    profiles = tmp_path / ".github" / "agents"
    profiles.mkdir(parents=True)
    assert modes.agent_profile_options(str(tmp_path)) == {"directories": [str(profiles)]}
