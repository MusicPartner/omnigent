"""Copilot SDK permission and execution modes: applied, read back, and never past policy."""

import asyncio
import sys
import types
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

# The shared dev venv has no Copilot SDK (it breaks pyrefly); skip there like other Copilot tests.
pytest.importorskip("copilot")
from copilot.rpc import ModeSetRequest, PermissionsSetModeRequest
from copilot.session_events import PermissionMode, PermissionRequestedData, SessionMode

from omnigent._fork import copilot_modes as modes
from omnigent._fork import patches
from omnigent.inner.copilot_executor import CopilotExecutor, CopilotProviderConfig
from omnigent.server.schemas import ElicitationResult
from tests.inner.test_copilot_executor import _install_fake_copilot, _user
from tests.inner.test_copilot_executor_hook import (
    _hook_input,
    _recording_evaluator,
    _shell_permission,
)

patches.install()


def runtime(permission: str = "manual", execution: str = "interactive", lifts_to: str = ""):
    """A session whose runtime reports *permission* and *execution*; autopilot may lift it."""
    state = {"permission": permission, "execution": SessionMode(execution)}

    async def set_mode(request: ModeSetRequest) -> None:
        state["execution"] = request.mode
        if lifts_to and request.mode is SessionMode.AUTOPILOT:
            state["permission"] = lifts_to

    async def set_permission(request: PermissionsSetModeRequest) -> None:
        state["permission"] = request.mode.value

    async def clear() -> None:
        state["permission"] = "manual"

    rpc = SimpleNamespace(
        permissions=SimpleNamespace(
            get_mode=AsyncMock(
                side_effect=lambda: SimpleNamespace(mode=PermissionMode(state["permission"]))
            ),
            set_mode=AsyncMock(side_effect=set_permission),
            clear_resume_escalation=AsyncMock(side_effect=clear),
        ),
        mode=SimpleNamespace(
            set=AsyncMock(side_effect=set_mode),
            get=AsyncMock(side_effect=lambda: state["execution"]),
        ),
    )
    return SimpleNamespace(rpc=rpc, permission_mode_result=None, state=state, on=lambda _: None)


def holder(permission: str, skills: str | list[str] = "all") -> SimpleNamespace:
    return SimpleNamespace(_sdk=SimpleNamespace(permission_mode=permission), _skills_filter=skills)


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
    enrolled("agent")
    session = runtime(applied)
    if message:
        with pytest.raises(RuntimeError, match=message):
            await modes.verify_session_modes(holder(requested), session)
    else:
        await modes.verify_session_modes(holder(requested), session)


async def test_refusal_reason_is_reported(enrolled) -> None:
    enrolled("agent")
    session = runtime("manual")
    session.permission_mode_result = SimpleNamespace(reason="managed_policy")
    with pytest.raises(RuntimeError, match="managed_policy"):
        await modes.verify_session_modes(holder("allow-all"), session)


@pytest.mark.parametrize(
    "permission", ["manual", "assisted", "allow-all", "bypassPermissions", ""]
)
async def test_a_session_the_server_did_not_enrol_makes_no_calls(
    permission: str, enrolled
) -> None:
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
    "permission,execution,mode,guarded",
    [
        ("manual", None, "manual", False),
        ("assisted", None, "assisted", True),
        # A spec value takes effect only for an enrolled session.
        ("allow-all", None, None, False),
        ("bypassPermissions", "agent", None, False),
        ("manual", "agent", "manual", False),
        ("manual", "plan", "manual", True),
        ("manual", "autopilot", "manual", True),
        ("assisted", "agent", "assisted", True),
        ("allow-all", "agent", "allow-all", True),
    ],
)
def test_session_options_follow_the_modes(
    permission: str, execution: str | None, mode: str | None, guarded: bool, enrolled, tmp_path
) -> None:
    enrolled(execution)
    built = options()
    original = built["hooks"]["handlers"]["on_pre_tool_use"]
    modes.apply_session_options(holder(permission), built, str(tmp_path))
    assert built["permissions"].get("mode") == mode
    assert (built["hooks"]["handlers"]["on_pre_tool_use"] is not original) is guarded


def test_plan_exit_needs_enrolment_and_shared_agents_do_not(
    enrolled, tmp_path, monkeypatch
) -> None:
    """The agents of the project and of the person come in every session, as in the CLI."""
    profiles = tmp_path / ".github" / "agents"
    own = tmp_path / "home" / "agents"
    monkeypatch.setenv("COPILOT_HOME", str(own.parent))

    def built_for(skills: str = "all") -> dict[str, Any]:
        built = options()
        modes.apply_session_options(holder("manual", skills), built, str(tmp_path))
        return built

    enrolled(None)
    assert built_for()["interaction"] == {} and "agents" not in built_for()
    profiles.mkdir(parents=True)
    assert built_for()["agents"] == {"directories": [str(profiles)]}
    own.mkdir(parents=True)
    assert built_for()["agents"] == {"directories": [str(profiles), str(own)]}
    assert "agents" not in built_for(skills="none")
    enrolled("plan")
    assert "on_exit_plan_mode_request" in built_for()["interaction"]
    assert built_for()["agents"] == {"directories": [str(profiles), str(own)]}
    assert built_for(skills="none")["agents"] == {"directories": [str(profiles)]}


@pytest.mark.parametrize(
    ("skills", "front_matter", "off", "loaded"),
    [
        ("all", "", ["docs"], True),
        (["review"], "", [], True),
        # An agent without the person's skills gets nothing else of the person either.
        ("none", "", [], False),
        ([], "", [], False),
        ("all", "mcp-servers: {docs: {command: x}}", [], True),
        ("all", "mcp-servers: {docs: {command: x}}", ["mail"], True),
        ("all", "mcp-servers: {docs: {command: x}}", ["docs"], False),
        ("all", "mcpServers: {Docs: {command: x}}", ["mail", "docs"], False),
        # Nobody can tell which servers these bring.
        ("all", "mcp_servers: [docs]", ["mail"], False),
        ("all", "description: a: b\nmcp-servers: {docs: {command: x}}", ["mail"], False),
        ("all", "description: a: b", ["mail"], True),
    ],
)
def test_the_persons_agents_stay_out_when_the_session_must_not_have_them(
    enrolled,
    tmp_path,
    monkeypatch,
    skills: str | list[str],
    front_matter: str,
    off: list[str],
    loaded: bool,
) -> None:
    own = tmp_path / "home" / "agents" / "team"
    own.mkdir(parents=True)
    (own / "probe.agent.md").write_text(f"---\n{front_matter}\n---\nText\n", encoding="utf-8")
    monkeypatch.setenv("COPILOT_HOME", str(tmp_path / "home"))
    monkeypatch.setattr("omnigent._fork.copilot_assets.disabled_copilot_servers", lambda: off)
    enrolled(None)
    built = options()

    modes.apply_session_options(holder("manual", skills), built, str(tmp_path))

    assert ("agents" in built) is loaded


def guarded_hook(action: str, reviewer):
    decisions = {
        "ask": {"permissionDecision": "ask", "permissionDecisionReason": "why"},
        "allow": None,
        "deny": {"permissionDecision": "deny", "permissionDecisionReason": "no"},
    }
    hook = modes.guard_hook(
        SimpleNamespace(_elicitation_handler=reviewer), AsyncMock(return_value=decisions[action])
    )
    return hook, {"toolName": "bash", "toolArgs": {"command": "pwd"}}


async def failing(*_args) -> bool:
    raise RuntimeError("the card could not be shown")


@pytest.mark.parametrize(
    "action,reviewer,expected",
    [
        ("ask", AsyncMock(return_value=True), "allow"),
        ("ask", AsyncMock(return_value=False), "deny"),
        ("ask", None, "deny"),
        ("ask", failing, "deny"),
        ("allow", AsyncMock(return_value=True), None),
        ("deny", AsyncMock(return_value=True), "deny"),
    ],
)
async def test_guarded_hook_asks_the_card_or_denies(action: str, reviewer, expected) -> None:
    hook, payload = guarded_hook(action, reviewer)
    decision = await hook(payload, {})
    assert (decision or {}).get("permissionDecision") == expected
    if isinstance(reviewer, AsyncMock):
        assert reviewer.await_count == (action == "ask")


@pytest.mark.parametrize("failure", ["parked evaluation", "slow card"])
async def test_an_abandoned_ask_is_denied_instead_of_stalling_the_turn(
    failure: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnigent.inner import acp_copilot_policy_hook

    monkeypatch.setattr(acp_copilot_policy_hook, "GATE_REVIEW_SECONDS", 0.05)

    async def never(*_args) -> bool:
        await asyncio.Event().wait()
        return True

    inner = (
        never
        if failure == "parked evaluation"
        else AsyncMock(
            return_value={"permissionDecision": "ask", "permissionDecisionReason": "why"}
        )
    )
    hook = modes.guard_hook(SimpleNamespace(_elicitation_handler=never), inner)
    decision = await asyncio.wait_for(
        hook({"toolName": "bash", "toolArgs": {"command": "pwd"}}, {}), timeout=2
    )
    assert decision["permissionDecision"] == "deny"


async def test_parallel_cards_are_answered_independently() -> None:
    answers = {"first": True, "second": False}

    async def reviewer(_name: str, arguments: dict) -> bool:
        await asyncio.sleep(0)
        return answers[arguments["command"]]

    hook, _ = guarded_hook("ask", reviewer)
    calls = (hook({"toolName": "bash", "toolArgs": {"command": c}}, {}) for c in answers)
    decisions = await asyncio.gather(*calls)
    assert [(d or {}).get("permissionDecision") for d in decisions] == ["allow", "deny"]


_YES = ElicitationResult(action="accept")


def _no(action: str = "decline", **content: str) -> ElicitationResult:
    return ElicitationResult(action=action, content=content or None)


@pytest.mark.parametrize(
    "answer,actions,expected",
    [
        (_YES, ["exit_only", "autopilot"], "exit_only"),
        (_YES, ["exit_only", "interactive", "autopilot"], "interactive"),
        (_YES, ["autopilot", "autopilot_fleet"], None),
        # Only Claude Code has the auto mode behind this flag.
        (
            ElicitationResult(action="accept", content={"allow_all_edits": True}),
            ["interactive", "autopilot"],
            "interactive",
        ),
        (_no(), ["exit_only"], None),
        (_no(feedback="Split step 2"), ["exit_only"], None),
        (_no("cancel", unattended_rejection="Nobody watches", feedback="x"), ["exit_only"], None),
        (None, ["exit_only"], None),
    ],
)
async def test_plan_exit_asks_prefers_interactive_and_never_picks_autopilot(
    answer: ElicitationResult | None, actions: list[str], expected: str | None
) -> None:
    show = AsyncMock(return_value=answer)
    executor = CopilotExecutor(github_token="fixture-token")
    executor._form_elicitation_handler = show
    request = {
        "summary": "s",
        "planContent": "# Plan",
        "actions": actions,
        "recommendedAction": "autopilot",
    }
    result = await modes.plan_exit_handler(executor)(request, {})
    if expected:
        assert result == {"approved": True, "selectedAction": expected}
    else:
        assert result["approved"] is False and "selectedAction" not in result
    told = result.get("feedback", "")
    content = (answer.content if answer else None) or {}
    assert content.get("unattended_rejection", content.get("feedback", "")) in told or expected
    if show.called:
        params = show.call_args.args[1]
        assert params.exit_plan_mode == {"plan": "# Plan"}
        # "Approve always" of the terminal client answers only a tool call.
        assert params.phase == "pre_tool_use"


async def test_plan_exit_without_a_user_is_refused() -> None:
    request = {"summary": "s", "actions": ["exit_only"], "recommendedAction": "exit_only"}
    executor = CopilotExecutor(github_token="fixture-token")
    result = await modes.plan_exit_handler(executor)(request, {})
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


@pytest.mark.parametrize(
    "text",
    [
        "/permissions allow-all",
        "  /ALLOW-ALL on",
        "\ufeff/permissions allow-all",
        "\u200b\u2060/yolo",
        "／autopilot on",
        "/add-dir /",
        "/fleet start",
        "/goal ship it",
    ],
)
async def test_a_turn_cannot_change_the_modes(
    monkeypatch: pytest.MonkeyPatch, enrolled, text: str
) -> None:
    enrolled("agent")
    state = _install_fake_copilot(monkeypatch, [[]])
    executor = CopilotExecutor(github_token="fixture-token")
    try:
        events = [event async for event in executor.run_turn([_user(text)], [], "")]
        assert [type(e).__name__ for e in events] == ["ExecutorError"]
        assert ("Set the goal with Goal" in events[0].message) is text.startswith("/goal")
        assert state["create_kwargs"] == [] and state["sent"] == []
    finally:
        await executor.close()


async def test_a_session_the_server_did_not_enrol_is_not_filtered(
    monkeypatch: pytest.MonkeyPatch, enrolled
) -> None:
    """With the feature off the SDK session behaves as it did before."""
    enrolled(None)
    state = _install_fake_copilot(monkeypatch, [[]])
    executor = CopilotExecutor(github_token="fixture-token")
    try:
        _ = [e async for e in executor.run_turn([_user("/permissions allow-all")], [], "")]
        assert state["sent"] == ["/permissions allow-all"]
    finally:
        await executor.close()


@pytest.mark.parametrize(
    "text", ["fix the tests", "explain /permissions", "/compactor", "/permit"]
)
async def test_ordinary_turns_run_and_pass_no_agent_mode(
    monkeypatch: pytest.MonkeyPatch, text: str
) -> None:
    state = _install_fake_copilot(monkeypatch, [[]])
    executor = CopilotExecutor(github_token="fixture-token")
    try:
        events = [event async for event in executor.run_turn([_user(text)], [], "")]
        assert not [e for e in events if type(e).__name__ == "ExecutorError"]
        assert state["sent"] == [text]
    finally:
        await executor.close()


def installed_runtime(monkeypatch: pytest.MonkeyPatch, session) -> None:
    """Give the fake SDK the mode requests and the runtime the real SDK has."""
    for request in (ModeSetRequest, PermissionsSetModeRequest):
        monkeypatch.setattr(sys.modules["copilot.rpc"], request.__name__, request, raising=False)
    events = types.ModuleType("copilot.session_events")
    events.SessionMode = SessionMode
    events.PermissionMode = PermissionMode
    monkeypatch.setitem(sys.modules, "copilot.session_events", events)
    monkeypatch.setattr(
        "tests.inner.test_copilot_executor._FakeSession.rpc", session.rpc, raising=False
    )


@pytest.mark.parametrize("execution", ["plan", "agent"])
async def test_the_tools_that_write_files_are_back_once_the_plan_is_approved(
    monkeypatch: pytest.MonkeyPatch, enrolled, execution: str
) -> None:
    """In Plan the model saved its plan with them, and the person got a card for it."""
    enrolled(execution)
    state = _install_fake_copilot(monkeypatch, [[], [], []])
    session = runtime("manual")
    installed_runtime(monkeypatch, session)
    names = ("sys_os_read", "sys_os_write", "sys_os_edit", "sys_os_shell")
    tools = [{"name": name, "description": "", "parameters": {}} for name in names]
    executor = CopilotExecutor(github_token="fixture-token")
    try:
        for text in ("plan it", "change it"):
            _ = [event async for event in executor.run_turn([_user(text)], tools, "")]
        if execution == "plan":
            executor._sdk.execution = "agent"  # as the runtime reports it after an approval
        _ = [event async for event in executor.run_turn([_user("go on")], tools, "")]
    finally:
        await executor.close()

    def given(options: dict[str, Any]) -> tuple[str, ...]:
        return tuple(tool.name for tool in options["tools"]["definitions"])

    [created] = map(given, state["create_kwargs"])
    resumed = [given(options) for _, options in state["resume_calls"]]
    if execution == "plan":
        assert (created, resumed) == (("sys_os_read", "sys_os_shell"), [names])
    else:
        assert (created, resumed) == (names, [])
    # The resume must not put the chat back into Plan.
    assert session.state["execution"] is SessionMode.INTERACTIVE


@pytest.mark.parametrize(
    "mode,execution", [("assisted", "agent"), ("manual", "autopilot"), ("allow-all", "plan")]
)
async def test_policy_ask_is_asked_in_the_hook_in_every_gated_session(
    monkeypatch: pytest.MonkeyPatch, enrolled, mode: str, execution: str
) -> None:
    enrolled(execution)
    state = _install_fake_copilot(monkeypatch, [[]])
    installed_runtime(monkeypatch, runtime(mode))
    monkeypatch.setenv("HARNESS_COPILOT_PERMISSION_MODE", mode)
    executor = CopilotExecutor(github_token="fixture-token")
    try:
        events = [event async for event in executor.run_turn([_user("hi")], [], "")]
        assert not [e for e in events if type(e).__name__ == "ExecutorError"]
        created = state["create_kwargs"][0]
        assert created["permissions"]["mode"] == mode
        executor._policy_evaluator = _recording_evaluator("POLICY_ACTION_ASK", "needs approval")
        hook = created["hooks"]["handlers"]["on_pre_tool_use"]
        # No reviewer is connected, so the ask is denied instead of left to the runtime.
        # The same call id again is denied too.
        for _ in range(2):
            denied = await hook(_hook_input("bash", {"command": "pwd"}), {})
            assert denied["permissionDecision"] == "deny"
        executor._elicitation_handler = AsyncMock(return_value=True)
        allowed = await hook(_hook_input("bash", {"command": "ls"}, call_id="call-2"), {})
        assert allowed == {"permissionDecision": "allow"}
    finally:
        await executor.close()


async def refreshed_turn(
    monkeypatch: pytest.MonkeyPatch, mode: str, session: SimpleNamespace, **restored: object
) -> tuple[list[str], dict]:
    """Run two turns; the second resumes with a new token into the *restored* modes.

    Gives the events of the second by name, and a reported mode by its own.
    """
    state = _install_fake_copilot(monkeypatch, [[], []])
    installed_runtime(monkeypatch, session)
    monkeypatch.setenv("HARNESS_COPILOT_PERMISSION_MODE", mode)
    keys = iter(["fixture-key-1", "fixture-key-2"])

    async def mint(_command: str, **_kwargs: str) -> str:
        return next(keys)

    monkeypatch.setattr("omnigent.inner.copilot_executor._mint_gateway_token", mint)
    client = sys.modules["copilot"].CopilotClient
    resume = client.resume_session

    async def resume_into_restored_modes(*args: object, **kwargs: object) -> object:
        session.state.update(restored)
        return await resume(*args, **kwargs)

    monkeypatch.setattr(client, "resume_session", resume_into_restored_modes)
    provider = CopilotProviderConfig(
        type="openai", base_url="https://llm.example.com", auth_command="unused"
    )
    executor = CopilotExecutor(model="fixture-model", provider=provider)
    try:
        _ = [event async for event in executor.run_turn([_user("one")], [], "")]
        [open_session] = executor._session_states.values()
        open_session.token_minted_at -= 3600
        events = [event async for event in executor.run_turn([_user("two")], [], "")]
        assert len(state["resume_calls"]) == 1
        return [getattr(event, "mode", type(event).__name__) for event in events], state
    finally:
        await executor.close()


@pytest.mark.parametrize("mode", ["manual", "assisted", "allow-all"])
async def test_a_session_resumed_with_a_new_token_gets_its_modes_again(
    monkeypatch: pytest.MonkeyPatch, enrolled, mode: str
) -> None:
    enrolled("agent")
    session = runtime(mode)
    names, state = await refreshed_turn(
        monkeypatch, mode, session, permission="allow-all", execution=SessionMode.AUTOPILOT
    )
    assert names == [mode, "TurnComplete"] and state["sent"] == ["one", "two"]
    session.rpc.permissions.clear_resume_escalation.assert_awaited_once_with()
    assert session.state == {"permission": mode, "execution": SessionMode.INTERACTIVE}


async def test_a_resumed_session_that_keeps_another_mode_sends_no_prompt(
    monkeypatch: pytest.MonkeyPatch, enrolled
) -> None:
    enrolled("agent")
    session = runtime("manual")
    session.rpc.permissions.set_mode = AsyncMock()
    session.rpc.permissions.clear_resume_escalation = AsyncMock()
    names, state = await refreshed_turn(monkeypatch, "manual", session, permission="allow-all")
    assert names == ["manual", "ExecutorError"] and state["sent"] == ["one"]


@pytest.mark.parametrize("approved", [True, False])
async def test_an_approved_plan_is_not_planned_again_after_a_new_token(
    monkeypatch: pytest.MonkeyPatch, enrolled, approved: bool
) -> None:
    enrolled("plan")
    session = runtime("manual")
    if approved:
        # The first turn ends in the mode an approved plan goes on in.
        session.rpc.mode.get.side_effect = [SessionMode.PLAN, *[SessionMode.INTERACTIVE] * 3]
    names, _ = await refreshed_turn(monkeypatch, "manual", session)
    # The page then shows that the chat has left the plan.
    assert names == ["manual" if approved else "plan", "TurnComplete"]
    wanted = SessionMode.INTERACTIVE if approved else SessionMode.PLAN
    assert session.rpc.mode.set.await_args.args[0].mode is wanted


async def test_a_refresh_makes_no_mode_calls_without_enrolment(
    monkeypatch: pytest.MonkeyPatch, enrolled
) -> None:
    enrolled(None)
    session = runtime("manual")
    names, _ = await refreshed_turn(monkeypatch, "manual", session)
    assert names == ["TurnComplete"]
    session.rpc.permissions.clear_resume_escalation.assert_not_awaited()
    session.rpc.mode.get.assert_not_awaited()


async def test_manual_agent_session_keeps_the_runtime_ask(
    monkeypatch: pytest.MonkeyPatch, enrolled
) -> None:
    enrolled("agent")
    state = _install_fake_copilot(monkeypatch, [[]])
    installed_runtime(monkeypatch, runtime("manual"))
    monkeypatch.setenv("HARNESS_COPILOT_PERMISSION_MODE", "manual")
    executor = CopilotExecutor(github_token="fixture-token")
    try:
        _ = [event async for event in executor.run_turn([_user("hi")], [], "")]
        executor._policy_evaluator = _recording_evaluator("POLICY_ACTION_ASK", "needs approval")
        hook = state["create_kwargs"][0]["hooks"]["handlers"]["on_pre_tool_use"]
        ask = await hook(_hook_input("bash", {"command": "pwd"}), {})
        assert ask["permissionDecision"] == "ask"
    finally:
        await executor.close()


async def test_a_spec_allow_all_without_enrolment_is_not_applied(
    monkeypatch: pytest.MonkeyPatch, enrolled
) -> None:
    enrolled(None)
    state = _install_fake_copilot(monkeypatch, [[]])
    monkeypatch.setenv("HARNESS_COPILOT_PERMISSION_MODE", "allow-all")
    executor = CopilotExecutor(github_token="fixture-token")
    try:
        events = [event async for event in executor.run_turn([_user("hi")], [], "")]
        assert not [e for e in events if type(e).__name__ == "ExecutorError"]
        assert "mode" not in state["create_kwargs"][0]["permissions"]
    finally:
        await executor.close()


async def test_session_that_did_not_get_allow_all_fails_to_start(
    monkeypatch: pytest.MonkeyPatch, enrolled
) -> None:
    enrolled("agent")
    _install_fake_copilot(monkeypatch, [[]])
    installed_runtime(monkeypatch, runtime("manual"))
    monkeypatch.setenv("HARNESS_COPILOT_PERMISSION_MODE", "allow-all")
    executor = CopilotExecutor(github_token="fixture-token")
    try:
        events = [event async for event in executor.run_turn([_user("hi")], [], "")]
        assert any("applied the manual permission mode" in str(e) for e in events)
    finally:
        await executor.close()


async def test_a_parked_policy_evaluation_does_not_stall_a_gated_session(
    monkeypatch: pytest.MonkeyPatch, enrolled
) -> None:
    """Through the installed hook chain: the server parks an ASK until a person answers."""
    from omnigent.inner import acp_copilot_policy_hook

    monkeypatch.setattr(acp_copilot_policy_hook, "GATE_REVIEW_SECONDS", 0.05)
    enrolled("agent")
    state = _install_fake_copilot(monkeypatch, [[]])
    installed_runtime(monkeypatch, runtime("assisted"))
    monkeypatch.setenv("HARNESS_COPILOT_PERMISSION_MODE", "assisted")
    executor = CopilotExecutor(github_token="fixture-token")
    try:
        _ = [event async for event in executor.run_turn([_user("hi")], [], "")]

        async def parked(_phase: str, _call: dict) -> SimpleNamespace:
            await asyncio.Event().wait()

        executor._policy_evaluator = parked
        hook = state["create_kwargs"][0]["hooks"]["handlers"]["on_pre_tool_use"]
        decision = await asyncio.wait_for(
            hook(_hook_input("bash", {"command": "pwd"}), {}), timeout=2
        )
        assert decision["permissionDecision"] == "deny"
    finally:
        await executor.close()


async def test_the_verdict_of_the_real_sdk_is_read(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HARNESS_COPILOT_PERMISSION_MODE", "assisted")
    sdk = CopilotExecutor()._sdk

    async def approved(assessment: dict[str, str]) -> bool:
        data = PermissionRequestedData.from_dict(
            {
                "requestId": "request-1",
                "permissionRequest": {
                    "kind": "url",
                    "url": "https://example.com",
                    "intention": "",
                },
                "assistedApprovalAssessment": assessment,
            }
        )
        return await sdk._review_approved(
            data.permission_request,
            {"session_id": "s", "assisted_approval_assessment": data.assisted_approval_assessment},
        )

    assert await approved({"status": "completed", "recommendation": "approve"})
    assert not await approved({"status": "completed", "recommendation": "requireApproval"})
    assert not await approved({"status": "excluded", "reason": "sandbox-bypass"})
    assert not await approved({"status": "failed", "reason": "timeout"})
