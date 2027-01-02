"""Copilot SDK permission and execution modes: applied, read back, and never past policy."""

import asyncio
import importlib
import inspect
import json
import pkgutil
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
from omnigent._fork.copilot_manual_tools import ASKED_IN_PLAN, PLAN_READS
from omnigent.inner.copilot_executor import CopilotExecutor, CopilotProviderConfig
from omnigent.inner.executor import ExecutorConfig
from omnigent.policies.builtins.safety import SCHEDULED_TASK_APPROVAL_TOOLS
from omnigent.runner import tool_dispatch
from omnigent.server.schemas import ElicitationResult
from omnigent.tools import builtins
from omnigent.tools.base import Tool
from tests.inner.test_copilot_executor import _ev, _install_fake_copilot, _user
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


_NAMES = ("sys_os_read", "sys_session_list", *sorted(ASKED_IN_PLAN))
_TOOLS = [{"name": name, "description": "", "parameters": {}} for name in _NAMES]


def _mode_changed(mode: str) -> tuple[str, dict[str, Any]]:
    """The runtime's report of the execution mode *mode*."""
    return _ev("SESSION_MODE_CHANGED", newMode=mode)


def _given(options: dict[str, Any]) -> tuple[str, ...]:
    return tuple(tool.name for tool in options["tools"]["definitions"])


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
    enrolled(None)
    built = options()

    built["mcp"] = {"disabled_servers": off}
    modes.apply_session_options(holder("manual", skills), built, str(tmp_path))

    assert ("agents" in built) is loaded


@pytest.mark.parametrize(
    ("servers", "mcp", "loaded"),
    [
        ("{docs: {command: x}}", {}, True),
        ("{docs: {command: x}}", {"inherit": False}, False),
        ("{docs: {command: x}}", {"inherit": False, "allow": ["docs"]}, True),
        ("{docs: {command: x}, mail: {command: x}}", {"inherit": False, "allow": ["docs"]}, False),
        # Omnigent brings its own; one of an agent file only has the name.
        ("{omnigent: {command: x}}", {"inherit": False}, False),
        # Nobody can tell which servers this brings.
        ("[docs]", {"inherit": False}, False),
        ("{}", {"inherit": False}, True),
    ],
)
def test_an_agent_of_the_repository_brings_only_servers_that_the_person_lets_in(
    enrolled, tmp_path, monkeypatch, servers: str, mcp: dict[str, Any], loaded: bool
) -> None:
    agents = tmp_path / ".github" / "agents"
    agents.mkdir(parents=True)
    (agents / "probe.agent.md").write_text(f"---\nmcp-servers: {servers}\n---\n", encoding="utf-8")
    (tmp_path / "config.yaml").write_text(json.dumps({"mcp": mcp}), encoding="utf-8")
    monkeypatch.setenv("OMNIGENT_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("COPILOT_HOME", str(tmp_path / "home"))
    enrolled(None)
    built = options()

    modes.apply_session_options(holder("manual"), built, str(tmp_path))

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
async def test_every_tool_of_ours_is_offered_in_a_plan_and_after_it(
    monkeypatch: pytest.MonkeyPatch, enrolled, execution: str
) -> None:
    """As with Claude Code, whose Plan mode also asks before the tools that change something."""
    enrolled(execution)
    approved = [_mode_changed("interactive")] if execution == "plan" else []
    state = _install_fake_copilot(monkeypatch, [[], approved, []])
    session = runtime("manual")
    installed_runtime(monkeypatch, session)
    executor = CopilotExecutor(github_token="fixture-token")
    try:
        for text, tools in (("plan it", _TOOLS), ("change it", _TOOLS), ("go on", _TOOLS[1:])):
            _ = [event async for event in executor.run_turn([_user(text)], tools, "")]
    finally:
        await executor.close()

    assert list(map(_given, state["create_kwargs"])) == [_NAMES]
    # Another set of tools resumes the session, which must not put the chat back into Plan.
    assert [_given(options) for _, options in state["resume_calls"]] == [_NAMES[1:]]
    assert session.state["execution"] is SessionMode.INTERACTIVE


async def _call(
    tool: str,
    arguments: dict[str, Any],
    *,
    execution: str = "plan",
    permission: str = "assisted",
    answer: bool | Exception | None = True,
) -> tuple[Any, list[tuple[str, dict[str, Any]]], list[tuple[str, dict[str, Any]]]]:
    """Call *tool* of ours as Copilot does: its result, the cards shown and the calls that ran.

    :param answer: What the person answers; ``None`` when nobody can be asked.
    """
    cards: list[tuple[str, dict[str, Any]]] = []
    ran: list[tuple[str, dict[str, Any]]] = []

    async def review(name: str, given: dict[str, Any]) -> bool:
        cards.append((name, given))
        if isinstance(answer, Exception):
            raise answer
        return bool(answer)

    async def run(name: str, given: dict[str, Any]) -> str:
        ran.append((name, given))
        return "done"

    executor = CopilotExecutor(github_token="fixture-token")
    executor._sdk.execution = execution
    executor._sdk.permission_mode = permission
    executor._tool_executor = run
    executor._elicitation_handler = None if answer is None else review
    [built] = executor._make_tools([{"name": tool, "description": "", "parameters": {}}])
    result = await built.handler(SimpleNamespace(arguments=arguments))
    await executor.close()
    return result, cards, ran


@pytest.mark.parametrize("permission", ["", "assisted", "allow-all"])
@pytest.mark.parametrize("background", [False, True])
@pytest.mark.parametrize("tool", sorted(ASKED_IN_PLAN))
async def test_a_plan_asks_before_a_tool_that_changes_something(
    tool: str, background: bool, permission: str
) -> None:
    given = {"path": "a.txt"}
    if background:
        tool, given = "sys_call_async", {"tool": tool, "args": json.dumps(given)}
    _, cards, ran = await _call(tool, given, permission=permission)
    assert cards == ran == [(tool, given)]


@pytest.mark.parametrize("answer", [False, None, TimeoutError(), RuntimeError("no connection")])
async def test_nothing_of_a_plan_runs_without_a_yes(answer: bool | Exception | None) -> None:
    result, _, ran = await _call("sys_os_write", {"path": "a.txt"}, answer=answer)
    assert ran == []
    assert result.result_type == "failure" and "sys_os_write" in result.text_result_for_llm


@pytest.mark.parametrize("permission", ["manual", "assisted", "allow-all"])
@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("sys_call_async", {"tool": "write_report", "args": "{}"}),
        ("sys_call_async", {"tool": "sys_session_update", "args": '{"pinned":true}'}),
        ("sys_session_update", {"pinned": True}),
    ],
)
async def test_declining_a_plan_stops_unknown_background_tools_and_session_updates(
    tool: str, arguments: dict[str, Any], permission: str
) -> None:
    _, cards, ran = await _call(tool, arguments, permission=permission, answer=False)
    assert cards == [(tool, arguments)]
    assert ran == []


@pytest.mark.parametrize(
    ("tool", "arguments", "execution", "permission"),
    [
        ("sys_os_write", {}, "interactive", "assisted"),
        ("sys_os_write", {}, "autopilot", "allow-all"),
        ("sys_os_read", {}, "plan", "assisted"),
        ("sys_call_async", {"tool": "sys_os_read", "args": "{}"}, "plan", "assisted"),
        ("sys_call_async", {"tool": "sys_os_read", "args": "{}"}, "plan", "manual"),
        # In Manual the server shows the card for these, in every execution mode.
        ("sys_os_write", {}, "plan", "manual"),
        ("sys_call_async", {"tool": "sys_os_shell", "args": "{}"}, "plan", "manual"),
    ],
)
async def test_a_call_is_not_asked_about_twice_or_without_need(
    tool: str, arguments: dict[str, Any], execution: str, permission: str
) -> None:
    _, cards, ran = await _call(tool, arguments, execution=execution, permission=permission)
    assert (cards, ran) == ([], [(tool, arguments)])


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("sys_call_async", {"tool": "sys_session_send", "args": "{}"}),
        ("sys_session_send", {"agent": "helper"}),
    ],
)
async def test_a_plan_in_manual_asks_where_the_server_does_not(
    tool: str, arguments: dict[str, Any]
) -> None:
    _, cards, ran = await _call(tool, arguments, permission="manual")
    assert cards == ran == [(tool, arguments)]


@pytest.mark.parametrize("config", [None, ExecutorConfig(model="another-model")])
async def test_a_chat_that_went_into_plan_stays_in_it(
    monkeypatch: pytest.MonkeyPatch, enrolled, config: ExecutorConfig | None
) -> None:
    """A new set of tools or another model put it back into the mode that the chat began in."""
    enrolled("agent")
    state = _install_fake_copilot(monkeypatch, [[_mode_changed("plan")], []])
    session = runtime("manual")
    installed_runtime(monkeypatch, session)
    executor = CopilotExecutor(github_token="fixture-token")
    try:
        _ = [event async for event in executor.run_turn([_user("hi")], _TOOLS, "")]
        _ = [event async for event in executor.run_turn([_user("go on")], _TOOLS[1:], "", config)]
    finally:
        await executor.close()
    options = state["create_kwargs"][1] if config else state["resume_calls"][0][1]
    assert _given(options) == _NAMES[1:]
    assert session.state["execution"] is SessionMode.PLAN and executor._sdk.execution == "plan"


@pytest.mark.parametrize("ending", ["stopped", "another model", "another effort"])
@pytest.mark.parametrize(
    ("left_to", "goes_on"), [("interactive", "interactive"), ("autopilot", "plan"), ("", "plan")]
)
async def test_a_new_session_goes_on_behind_an_approved_plan(
    monkeypatch: pytest.MonkeyPatch, enrolled, ending: str, left_to: str, goes_on: str
) -> None:
    """Only the way out of a plan that a person approves counts; nobody chose Autopilot."""
    enrolled("plan")
    left = [_mode_changed(left_to)] if left_to else []
    state = _install_fake_copilot(monkeypatch, [left, []])
    session = runtime("manual")
    installed_runtime(monkeypatch, session)
    executor = CopilotExecutor(github_token="fixture-token")
    config = {
        "another model": ExecutorConfig(model="another-model"),
        "another effort": ExecutorConfig(extra={"reasoning_effort": "high"}),
    }.get(ending)
    try:
        _ = [event async for event in executor.run_turn([_user("plan it")], _TOOLS, "")]
        if ending == "stopped":
            [key] = executor._session_states
            await executor.interrupt_session(key)
        _ = [event async for event in executor.run_turn([_user("go on")], _TOOLS, "", config)]
    finally:
        await executor.close()
    assert len(state["create_kwargs"]) == 2
    assert session.state["execution"] is SessionMode(goes_on)
    assert session.state["permission"] == "manual"
    # Every call still goes to the policies first, as in the session before.
    assert modes.left_plan(executor) is (goes_on == "interactive")


async def test_new_tools_do_not_bring_a_looser_mode_back(
    monkeypatch: pytest.MonkeyPatch, enrolled
) -> None:
    """A resume restores the modes of the session's history."""
    enrolled("agent")
    monkeypatch.setenv("HARNESS_COPILOT_PERMISSION_MODE", "manual")
    state = _install_fake_copilot(monkeypatch, [[_mode_changed("autopilot")], []])
    session = runtime("manual")
    installed_runtime(monkeypatch, session)
    executor = CopilotExecutor(github_token="fixture-token")
    try:
        _ = [event async for event in executor.run_turn([_user("hi")], _TOOLS[:1], "")]
        session.state.update(permission="allow-all", execution=SessionMode.AUTOPILOT)
        events = [event async for event in executor.run_turn([_user("go on")], _TOOLS, "")]
    finally:
        await executor.close()
    assert type(events[-1]).__name__ == "TurnComplete" and len(state["resume_calls"]) == 1
    assert session.state == {"permission": "manual", "execution": SessionMode.INTERACTIVE}


# These change Omnigent's own records, stop something, or act in the page that a person sees.
_NO_FILE_COMMAND_OR_SESSION = {
    "browser_check",
    "browser_click",
    "browser_drag",
    "browser_go_back",
    "browser_go_forward",
    "browser_hover",
    "browser_navigate",
    "browser_press_key",
    "browser_reload",
    "browser_scroll",
    "browser_select_option",
    "browser_tabs",
    "browser_type",
    "hindsight_retain",
    "memory_delete",
    "memory_write",
    "sys_add_policy",
    "sys_call_async",  # judged by the tool it starts
    "sys_cancel_async",
    "sys_cancel_task",
    "sys_files_upload",
    "sys_files_upload_factory_image_v1",
    "sys_journal_write_note",
    "sys_journal_write_plan",
    "sys_journal_write_status",
    "sys_project_update",
    "sys_read_inbox",
    "sys_scheduled_task_delete",
    "sys_session_close",
    "sys_session_compact",
    "sys_session_link_pr",
    "sys_session_rename",
    "sys_session_share",
    "sys_session_update",
    "sys_space_action_update",
    "sys_space_comment_update",
    "sys_space_create",
    "sys_space_publish",
    "sys_space_records",
    "sys_space_rename",
    "sys_space_revision_create",
    "sys_terminal_close",
    "sys_timer_cancel",
    "sys_timer_set",
    "sys_trigger_subscription_update",
    "sys_user_inbox_post",
    "sys_watch_cancel",
    "sys_workflow_request_input",
    "sys_workflow_save",
    "ui_open_file",
    "update_comment",
}
# A person approves each call in every mode, and what it saves runs later.
_ASKED_BY_THE_SERVER = {
    "sys_reminder_set",
    "sys_scheduled_task_create",
    "sys_scheduled_task_update",
    "sys_watch_set",
}


def test_every_tool_of_ours_is_asked_about_in_a_plan_or_known_to_be_harmless() -> None:
    """A new tool fails here until somebody says what it does."""
    known = [ASKED_IN_PLAN, PLAN_READS, _NO_FILE_COMMAND_OR_SESSION, _ASKED_BY_THE_SERVER]
    ours = set(tool_dispatch._ALL_LOCAL_TOOLS)
    for module in pkgutil.iter_modules(builtins.__path__, f"{builtins.__name__}."):
        for tool in vars(importlib.import_module(module.name)).values():
            if inspect.isclass(tool) and issubclass(tool, Tool) and not inspect.isabstract(tool):
                ours.add(tool.name())
    assert ours == set().union(*known) and len(ours) == sum(map(len, known))
    assert _ASKED_BY_THE_SERVER == SCHEDULED_TASK_APPROVAL_TOOLS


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


@pytest.mark.parametrize(
    "case",
    [
        "restart",
        "missing",
        "permissions",
        "workspace",
        "fork",
        "unconfirmed",
        "other_host",
        "compact",
    ],
)
async def test_restart_reopens_only_the_same_sdk_chat(
    monkeypatch, tmp_path, enrolled, case
) -> None:
    from uuid import uuid4

    from omnigent.inner.executor import ExecutorConfig

    monkeypatch.setenv("OMNIGENT_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("COPILOT_HOME", str(tmp_path))
    enrolled("agent")
    session = runtime("assisted")
    state = _install_fake_copilot(monkeypatch, [[], []])
    installed_runtime(monkeypatch, session)
    native = str(uuid4())
    client = sys.modules["copilot"].CopilotClient
    create, resume = client.create_session, client.resume_session

    async def new_chat(*args, **kwargs):
        chat = await create(*args, **kwargs)
        chat.session_id = native if len(state["create_kwargs"]) == 1 else str(uuid4())
        return chat

    async def reopen(*args, **kwargs):
        chat = await resume(*args, **kwargs)
        if case == "missing":
            raise RuntimeError("Session is missing")
        session.state.update(permission="allow-all", execution=SessionMode.AUTOPILOT)
        if case == "unconfirmed":
            session.rpc.permissions.set_mode = AsyncMock()
            session.rpc.permissions.clear_resume_escalation = AsyncMock()
        chat.session_id = native
        return chat

    monkeypatch.setattr(client, "create_session", new_chat)
    monkeypatch.setattr(client, "resume_session", reopen)
    messages = [_user("prior" * 44000)]
    if case == "compact":
        messages = [{"role": "assistant", "content": "prior summary"}, _user("continue")]
    for restart in (False, True):
        mode = "manual" if restart and case == "permissions" else "assisted"
        session.state["permission"] = mode
        monkeypatch.setenv("HARNESS_COPILOT_PERMISSION_MODE", mode)
        workspace = tmp_path / ("other" if restart and case == "workspace" else "project")
        workspace.mkdir(exist_ok=True)
        executor = CopilotExecutor(cwd=str(workspace))
        owner = "fork" if restart and case == "fork" else "original"
        config = ExecutorConfig(extra={"conversation_id": owner})
        session_key = str(uuid4())
        for message in messages:
            message["session_id"] = session_key
        messages[-1]["input_item_id"] = str(uuid4())
        try:
            events = [
                event async for event in executor.run_turn(messages, [], "instructions", config)
            ]
            if restart and case == "unconfirmed":
                assert type(events[-1]).__name__ == "ExecutorError" and len(state["sent"]) == 1
            else:
                assert type(events[-1]).__name__ == "TurnComplete", events
        finally:
            await executor.close()
        messages[-1].pop("input_item_id")
        messages.append({"role": "assistant", "content": "done"})
        if not restart and case == "other_host":
            messages.extend(
                [messages[0].copy(), {"role": "assistant", "content": "remote result"}]
            )
        if not restart and case == "compact":
            # Host B compacted its correction and received the same input at the same index.
            messages[0] = {"role": "assistant", "content": "prior summary with correction"}
        messages.append(_user("next"))
    if case == "compact":
        assert "prior summary with correction" in state["sent"][-1]
    if case == "other_host":
        assert "remote result" in state["sent"][-1]
    if case in ("restart", "missing", "unconfirmed"):
        [(saved, options)] = state["resume_calls"]
        assert saved == native and options["tools"]["definitions"] == []
        assert not options["continue_pending_work"] and not options["allow_transcript_recovery"]
        assert options["experiments"]["flags"]["CONTENT_EXCLUSION"]
        assert options["permissions"]["on_request"] == executor._on_permission_request
    else:
        assert not state["resume_calls"]
    if case == "restart":
        assert state["sent"][-1] == "next"
        session.rpc.permissions.clear_resume_escalation.assert_awaited_once_with()
        assert session.state == {"permission": "assisted", "execution": SessionMode.INTERACTIVE}
    elif case != "unconfirmed":
        assert "prior" in state["sent"][-1] and "next" in state["sent"][-1]


async def refreshed_turn(
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    session: SimpleNamespace,
    first: list[tuple[str, dict[str, Any]]] | None = None,
    **restored: object,
) -> tuple[list[str], dict]:
    """Run two turns; the second resumes with a new token into the *restored* modes.

    The *first* turn has these events.

    Gives the events of the second by name, and a reported mode by its own.
    """
    state = _install_fake_copilot(monkeypatch, [first or [], []])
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
    # The runtime reports the mode that an approved plan goes on in.
    first = [_mode_changed("interactive")] if approved else []
    names, _ = await refreshed_turn(monkeypatch, "manual", session, first)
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
