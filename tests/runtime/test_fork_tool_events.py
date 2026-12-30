"""The tool-event contract: registries, one evaluation per call, port and platform dialect."""

from __future__ import annotations

import asyncio
import itertools
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest

from omnigent import _platform
from omnigent.inner import copilot_harness
from omnigent.inner.windows_tool_dialect import WindowsShellDialect
from omnigent.runner.policy_proxy import _evaluate_policy_via_omnigent
from omnigent.runtime import tool_events
from omnigent.runtime.harnesses._executor_adapter import ExecutorAdapter
from omnigent.runtime.tool_events import (
    AskDisposition,
    BridgePort,
    EvaluatedToolCalls,
    PolicyToolCall,
    ToolCallEvent,
    ToolDecision,
    ToolVocabulary,
    apply_dialects,
    ask_disposition,
    evaluate_tool_call,
)
from omnigent.server.schemas import ElicitationRequestParams, ElicitationResult


@pytest.fixture(autouse=True)
def _fresh_registries(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("_vocabularies", "_dialects", "_ask_dispositions"):
        monkeypatch.setattr(tool_events, name, tool_events._Registry())


def _event(**overrides: Any) -> ToolCallEvent:
    fields: dict[str, Any] = {
        "harness": "copilot",
        "call_id": "call_1",
        "vendor_name": "shell",
        "vendor_kind": "shell",
        "arguments": {"command": "ls"},
        "cwd": None,
        "source": "permission_request",
    }
    return ToolCallEvent(**{**fields, **overrides})


class _Evaluator:
    def __init__(self, action: str = "POLICY_ACTION_ALLOW", fail: bool = False) -> None:
        self.action, self.fail, self.seen = action, fail, []

    async def __call__(self, phase: str, data: dict[str, object]) -> object:
        self.seen.append((phase, data))
        if self.fail:
            raise RuntimeError("evaluator down")
        return SimpleNamespace(action=self.action, reason="why", data=None)


def _port(evaluator: _Evaluator | None, *, approve: bool | None = True) -> BridgePort:
    """The port of an executor with *evaluator* and a reviewer; ``approve=None`` has none."""

    async def approval(name: str, arguments: dict[str, object]) -> bool:
        return approve

    async def echo(*args: Any) -> Any:
        return args[-1]

    port = BridgePort(
        SimpleNamespace(
            _policy_evaluator=evaluator,
            _elicitation_handler=None if approve is None else approval,
        )
    )
    port.question_bridge = echo
    return port


def test_registration_closes_at_the_first_read() -> None:
    registry = tool_events._Registry[str]()
    registry.register("a")
    assert registry.items() == ("a",)
    with pytest.raises(RuntimeError, match="frozen"):
        registry.register("b")


def test_dialects_apply_in_registration_order() -> None:
    class Rename:
        def __init__(self, id: str, old: str, new: str) -> None:
            self.id, self.old, self.new = id, old, new

        def normalise(self, event: ToolCallEvent, call: PolicyToolCall) -> PolicyToolCall:
            return PolicyToolCall(self.new, call.arguments) if call.name == self.old else call

    tool_events.register_dialect(Rename("one", "shell", "mid"))
    tool_events.register_dialect(Rename("two", "mid", "last"))
    call = PolicyToolCall("shell", {})
    assert apply_dialects(_event(), call).name == "last"
    assert apply_dialects(_event(), PolicyToolCall("view", {})).name == "view"


def test_the_first_disposition_that_rejects_wins() -> None:
    class Provider:
        def __init__(self, id: str, answer: AskDisposition | None) -> None:
            self.id, self.answer = id, answer

        def disposition(self, ask: Any) -> AskDisposition | None:
            return self.answer

    result = SimpleNamespace(reason="r")
    tool_events.register_ask_disposition(Provider("leaves", None))
    tool_events.register_ask_disposition(Provider("first", AskDisposition("no")))
    tool_events.register_ask_disposition(Provider("second", AskDisposition("never")))
    assert ask_disposition(None, "tool", result, "tool_call") == AskDisposition("no")  # type: ignore[arg-type]


def test_an_ask_without_a_tool_goes_by_its_phase() -> None:
    class Provider:
        id = "names"

        def disposition(self, ask: Any) -> AskDisposition | None:
            return AskDisposition(ask.tool)

    result = SimpleNamespace(reason="r")
    tool_events.register_ask_disposition(Provider())
    settled = ask_disposition(None, None, result, "llm_request")  # type: ignore[arg-type]
    assert settled == AskDisposition("llm_request")


def test_an_ask_without_a_disposition_shows_its_card() -> None:
    result = SimpleNamespace(reason="r")
    assert ask_disposition(None, "tool", result, "tool_call") is None  # type: ignore[arg-type]


def test_a_disposition_body_is_the_native_deny_envelope() -> None:
    assert AskDisposition("no").native_hook_body() == {
        "result": "POLICY_ACTION_DENY",
        "reason": "no",
    }
    assert AskDisposition("no", {"unattended_rejection": True}).native_hook_body() == {
        "result": "POLICY_ACTION_DENY",
        "reason": "no",
        "data": {"unattended_rejection": True},
    }


async def test_a_call_is_evaluated_once_across_both_paths() -> None:
    evaluator, evaluated = _Evaluator("POLICY_ACTION_ASK"), EvaluatedToolCalls()
    call = PolicyToolCall("shell", {"command": "ls"})
    first = await evaluate_tool_call(evaluator, evaluated, "call_1", call, "/work")
    again = await evaluate_tool_call(evaluator, evaluated, "call_1", call, "/work")
    assert first == again == tool_events.ToolDecision("ask", "why")
    assert evaluator.seen == [
        (
            "PHASE_TOOL_CALL",
            {"name": "shell", "arguments": {"command": "ls"}, "_hook_cwd": "/work"},
        )
    ]
    # A call without an id cannot be matched, so each sighting is evaluated.
    await evaluate_tool_call(evaluator, evaluated, None, call, None)
    await evaluate_tool_call(evaluator, evaluated, None, call, None)
    assert len(evaluator.seen) == 3


@pytest.mark.parametrize(
    "evaluator,expected",
    [
        (_Evaluator("POLICY_ACTION_DENY"), ("deny", "why")),
        (_Evaluator("POLICY_ACTION_UNSPECIFIED"), ("allow", "why")),
        (_Evaluator(fail=True), ("deny", "policy check failed")),
    ],
)
async def test_an_unevaluable_call_is_denied_not_run_unchecked(
    evaluator: _Evaluator, expected: tuple[str, str]
) -> None:
    decision = await evaluate_tool_call(
        evaluator, EvaluatedToolCalls(), "call_1", PolicyToolCall("shell", {}), None
    )
    assert (decision.action, decision.reason) == expected


@pytest.mark.parametrize(
    "evaluator,default,declared",
    [
        (_Evaluator(fail=True), "deny", "ask"),
        (None, "deny", "allow"),
        (_Evaluator("POLICY_ACTION_NEW"), "pending", "deny"),
        (_Evaluator(""), "allow", "deny"),
        (_Evaluator("POLICY_ACTION_DENY"), "deny", "deny"),
    ],
)
async def test_a_vocabulary_declares_the_answer_to_a_call_policies_did_not_settle(
    evaluator: _Evaluator | None, default: str, declared: str
) -> None:
    tool_events.register_vocabulary(
        ToolVocabulary(
            "strict",
            "module.Executor",
            on_error=ToolDecision("ask", "check failed"),
            without_evaluator=ToolDecision("allow", ""),
            on_unknown="deny",
            on_empty="deny",
        )
    )
    for harness, expected in (("copilot", default), ("strict", declared)):
        port = _port(evaluator)
        # The second sighting of the call id repeats the first answer.
        answers = [(await port.pre_tool(_event(harness=harness))).action for _ in range(2)]
        assert answers == [expected, expected]


@pytest.mark.parametrize("verdict", ["", "POLICY_ACTION_NEW"])
def test_a_harness_that_may_run_tools_unasked_refuses_an_unreadable_verdict(verdict: str) -> None:
    from omnigent.inner.tool_vocabularies import VOCABULARIES

    by_harness = {vocabulary.harness: vocabulary for vocabulary in VOCABULARIES}
    for harness in ("codex", "copilot"):
        assert tool_events._decision(by_harness[harness], verdict, "").action == "deny"


def test_the_bounded_cache_forgets_the_oldest_call(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tool_events, "_MAX_REMEMBERED_CALLS", 2)
    evaluated = EvaluatedToolCalls()
    for call_id in ("a", "b", "c"):
        evaluated.claim(call_id)
    assert [evaluated.claim(call_id) is None for call_id in ("c", "b", "a")] == [
        False,
        False,
        True,
    ]


async def test_the_port_names_a_call_by_its_vocabulary_then_the_dialect() -> None:
    class Vocabulary(ToolVocabulary):
        def policy_call(self, event: ToolCallEvent) -> PolicyToolCall:
            return PolicyToolCall("shell", dict(event.arguments))

    class Dialect:
        id = "upper"

        def normalise(self, event: ToolCallEvent, call: PolicyToolCall) -> PolicyToolCall:
            return PolicyToolCall(call.name.upper(), call.arguments)

    tool_events.register_vocabulary(Vocabulary("copilot", "module.Executor"))
    tool_events.register_dialect(Dialect())
    evaluator = _Evaluator()
    decision = await _port(evaluator).pre_tool(_event(vendor_name="bash"))
    assert decision.action == "allow"
    assert evaluator.seen[0][1]["name"] == "SHELL"


async def test_an_approved_permission_is_one_time() -> None:
    approved = await _port(_Evaluator()).permission(_event())
    assert (approved.outcome, approved.option_id) == ("approve_once", None)


@pytest.mark.parametrize("vocabulary_cancels", [None, True, False])
async def test_a_declined_permission_cancels_the_turn_unless_its_vocabulary_says_not(
    vocabulary_cancels: bool | None,
) -> None:
    if vocabulary_cancels is not None:
        tool_events.register_vocabulary(
            ToolVocabulary("copilot", "module.Executor", decline_cancels_turn=vocabulary_cancels)
        )
    declined = await _port(_Evaluator(), approve=False).permission(_event())
    assert declined.outcome == "reject"
    assert declined.declined is True
    assert declined.cancel_turn is (vocabulary_cancels is not False)


_CARD_REFUSAL = "Denied via Omnigent approval UI"
_NO_REVIEWER = "Copilot requested approval but no UI is available"


def _expected_permission(
    action: str, mode: str, managed: bool, needs_reviewer: bool, approve: bool | None
) -> tuple[str, str | None]:
    """The permission rule, written out apart from the port's code."""
    verdict = action.removeprefix("POLICY_ACTION_")
    if verdict == "DENY":
        return "reject", "Denied by Omnigent policy: why"
    if verdict in ("", "ALLOW", "UNSPECIFIED") and mode == "bypassPermissions" and not managed:
        return "approve_once", None
    if approve is not None:
        return ("approve_once", None) if approve else ("reject", _CARD_REFUSAL)
    if managed:
        return "reject", "Managed approval required"
    if verdict == "ASK" or needs_reviewer:
        return "reject", _NO_REVIEWER
    return "approve_once", None


@pytest.mark.parametrize(
    "action",
    [
        "",
        *(f"POLICY_ACTION_{v}" for v in ("UNSPECIFIED", "ALLOW", "ASK", "DENY", "NEW")),
        "pending",
    ],
)
@pytest.mark.parametrize("approve", [True, False, None])
async def test_a_permission_is_decided_by_policy_then_mode_then_a_person(
    action: str, approve: bool | None
) -> None:
    for mode, managed, needs_reviewer in itertools.product(
        ("", "manual", "bypassPermissions"), (False, True), (False, True)
    ):
        port = _port(_Evaluator(action), approve=approve)
        if action == "pending":  # the pre-tool hook is still evaluating this call
            port.evaluated.claim("call_1")
        decision = await port.permission(
            _event(permission_mode=mode, managed_approval=managed, needs_reviewer=needs_reviewer)
        )
        expected = _expected_permission(action, mode, managed, needs_reviewer, approve)
        assert (decision.outcome, decision.feedback) == expected
        assert decision.declined is (decision.feedback == _CARD_REFUSAL)
        # Only a person's refusal may end the turn.
        assert decision.cancel_turn is (decision.outcome == "approve_once" or decision.declined)


async def test_a_failed_permission_evaluation_raises_and_is_never_remembered_as_allowed() -> None:
    port = _port(_Evaluator(fail=True))
    with pytest.raises(RuntimeError, match="evaluator down"):
        await port.permission(_event())
    assert port.evaluated.claim("call_1") == ("pending", "")


@pytest.mark.parametrize(
    ("evaluator", "told"),
    [
        (_Evaluator("POLICY_ACTION_DENY"), "[Policy violation] why"),
        (_Evaluator("POLICY_ACTION_ASK"), None),
        (_Evaluator("POLICY_ACTION_ALLOW"), None),
        (_Evaluator(fail=True), None),
        (None, None),
    ],
)
async def test_a_policy_against_a_result_tells_the_model(
    evaluator: _Evaluator | None, told: str | None
) -> None:
    call = PolicyToolCall("shell", {"command": "ls"})
    assert await _port(evaluator).post_tool(call, {"tool_response": "a.txt"}) == told
    if evaluator is not None:
        ((phase, data),) = evaluator.seen
        assert phase == "PHASE_TOOL_RESULT" and data["result"] == "a.txt"
        assert data["request_data"] == {"name": "shell", "arguments": {"command": "ls"}}


@pytest.mark.parametrize(
    ("status", "body", "told"),
    [
        (503, {}, None),
        (200, {"result": "POLICY_ACTION_DENY", "reason": "why"}, "[Policy violation] why"),
    ],
    ids=["outage", "refusal"],
)
async def test_an_outage_of_the_policy_check_is_not_told_as_a_violation(
    status: int, body: dict[str, str], told: str | None
) -> None:
    posted: list[dict[str, Any]] = []

    def harness(request: httpx.Request) -> httpx.Response:
        posted.append(json.loads(request.content))
        return httpx.Response(200, json={})

    async def evaluate(phase: str, data: dict[str, Any]) -> object:
        answers = httpx.MockTransport(lambda _request: httpx.Response(status, json=body))
        async with (
            httpx.AsyncClient(transport=answers, base_url="http://server.example") as server,
            httpx.AsyncClient(
                transport=httpx.MockTransport(harness), base_url="http://harness.example"
            ) as client,
        ):
            await _evaluate_policy_via_omnigent(
                server_client=server,
                harness_client=client,
                conversation_id="conv_1",
                evaluation_id="poleval_1",
                phase=phase,
                data=data,
            )
        return SimpleNamespace(action=posted[-1]["action"], reason=posted[-1].get("reason"))

    call = PolicyToolCall("shell", {"command": "ls"})
    assert await _port(evaluate).post_tool(call, {"tool_response": "a.txt"}) == told


async def test_a_tool_allowed_for_the_session_is_not_asked_about_but_still_judged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    vocabulary = ToolVocabulary("copilot", "module.Executor", decline_cancels_turn=False)
    monkeypatch.setattr(tool_events, "vocabulary_of", lambda _executor: vocabulary)
    evaluator = _Evaluator()
    shown: list[object] = []
    answer = ElicitationResult(action="accept", content={"remember": True})
    adapter = ExecutorAdapter(executor_factory=lambda: SimpleNamespace())

    async def show(_elicitation_id: str, card: ElicitationRequestParams) -> ElicitationResult:
        shown.append(card.model_dump().get("remember_scope"))
        return answer

    monkeypatch.setattr(adapter, "_stable_form_elicitation_handler", show)
    executor = SimpleNamespace(_policy_evaluator=evaluator)
    tool_events.install_port(adapter, executor)
    port = tool_events.tool_event_port(executor)

    async def ask(call: str, verdict: str = "ALLOW", **fields: Any) -> tuple[str, list[object]]:
        evaluator.action = f"POLICY_ACTION_{verdict}"
        shown.clear()
        event = _event(call_id=call, **{"session_rule": "shell", **fields})
        return (await port.permission(event)).outcome, list(shown)

    # Neither a policy's question nor an organization's can be answered for the session.
    assert await ask("policy", "ASK") == ("approve_once", [None])
    assert await ask("managed", managed_approval=True) == ("approve_once", [None])
    assert port.session_rules == set()
    offered: list[object] = [{"tool": "shell"}]
    answer = ElicitationResult(action="accept")
    assert await ask("once") == ("approve_once", offered)
    answer = ElicitationResult(action="decline", content={"remember": True})
    assert await ask("refused") == ("reject", offered)
    answer = ElicitationResult(action="accept", content={"remember": True})
    assert await ask("chosen") == ("approve_once", offered)

    evaluator.seen.clear()
    assert await ask("later") == ("approve_once", [])
    assert len(evaluator.seen) == 1
    assert await ask("denied", "DENY") == ("reject", [])
    assert await ask("policy again", "ASK") == ("approve_once", [None])
    assert await ask("managed again", managed_approval=True) == ("approve_once", [None])
    assert await ask("other tool", session_rule="files/read") == (
        "approve_once",
        [{"tool": "files/read"}],
    )
    assert await ask("no rule", session_rule=None) == ("approve_once", [None])


@pytest.mark.parametrize(
    "harness,action",
    [
        *(("unregistered", "deny"), ("codex", "deny")),
        *((harness, "allow") for harness in ("acp", "claude-sdk", "copilot")),
    ],
)
async def test_without_an_evaluator_both_paths_give_the_vocabularys_answer(
    harness: str, action: str
) -> None:
    from omnigent.inner.tool_vocabularies import VOCABULARIES

    for vocabulary in VOCABULARIES:
        tool_events.register_vocabulary(vocabulary)
    port = _port(None, approve=None)
    # The same call id on both paths: the first answer must not leave a pending mark.
    assert (await port.pre_tool(_event(harness=harness))).action == action
    asked = await port.permission(_event(harness=harness))
    assert asked.outcome == ("approve_once" if action == "allow" else "reject")


async def test_the_adapter_keeps_bridges_an_executor_already_has() -> None:
    async def preset(_name: str, _arguments: dict[str, object]) -> bool:
        return True

    executor = SimpleNamespace(_elicitation_handler=preset)
    path = f"{SimpleNamespace.__module__}.{SimpleNamespace.__qualname__}"
    tool_events.register_vocabulary(ToolVocabulary("copilot", path, decline_cancels_turn=False))
    adapter: Any = SimpleNamespace(_stable_ask_question_handler=preset)
    assert tool_events.prepare_executor(adapter, executor, "Be brief.") == "Be brief."
    assert executor._elicitation_handler is preset
    assert tool_events.tool_event_port(executor).question_bridge is preset


async def test_the_port_forwards_questions() -> None:
    assert await _port(None).ask_question({"questions": []}) == {"questions": []}


@pytest.mark.parametrize(
    "is_windows,event,call,expected",
    [
        (True, _event(), PolicyToolCall("shell", {}), "PowerShell"),
        (False, _event(), PolicyToolCall("shell", {}), "shell"),
        (True, _event(vendor_kind="read"), PolicyToolCall("view", {}), "view"),
        *(
            (is_windows, _event(harness=harness), PolicyToolCall(name, {}), expected)
            for harness in ("codex", "codex-native")
            for is_windows, name, expected in (
                (True, "Bash", "PowerShell"),
                (False, "Bash", "Bash"),
                (True, "shell", "shell"),
                (True, "apply_patch", "apply_patch"),
            )
        ),
        # Claude Code on Windows has a real Bash next to its PowerShell tool.
        (True, _event(harness="claude-sdk"), PolicyToolCall("Bash", {}), "Bash"),
        # The server reads an ACP command as PowerShell when the session's host runs it there.
        (
            True,
            _event(harness="acp", vendor_kind="execute"),
            PolicyToolCall("sys_os_shell", {"command": "Remove-Item x"}),
            "sys_os_shell",
        ),
        (True, _event(harness="acp", vendor_kind="read"), PolicyToolCall("shell", {}), "shell"),
    ],
)
def test_windows_names_shell_calls_powershell(
    monkeypatch: pytest.MonkeyPatch,
    is_windows: bool,
    event: ToolCallEvent,
    call: PolicyToolCall,
    expected: str,
) -> None:
    monkeypatch.setattr(_platform, "IS_WINDOWS", is_windows)
    assert WindowsShellDialect().normalise(event, call).name == expected


_LONG = "Get-ChildItem " + "x" * 400 + "; Remove-Item report.txt"


@pytest.mark.parametrize(
    ("tool_name", "tool_input", "whole"),
    [
        ("Bash", {"command": _LONG, "description": "List"}, True),  # Claude SDK
        ("apply_patch", {"command": _LONG}, True),  # Codex SDK
        ("shell", {"kind": "shell", "fullCommandText": _LONG, "command": _LONG}, True),  # Copilot
        ("Write", {"command": "Remove-Item x", "content": "hi"}, True),
        ("Bash", {"command": ["x" * 400]}, False),
        ("Write", {"content": "x" * 400}, False),
        ("apply_patch", "x" * 400, False),
        ("apply_patch", "x" * 1400, False),
        ("apply_patch", "\ud83d" * 200, False),  # over the limit only once escaped
        ("Bash", {"command": _LONG, "at": object()}, False),  # not JSON
    ],
)
def test_a_card_carries_the_whole_call_of_a_command(
    tool_name: str, tool_input: Any, whole: bool
) -> None:
    adapter = ExecutorAdapter(executor_factory=lambda: SimpleNamespace())
    card = adapter._permission_card(tool_name, tool_input).model_dump()
    assert card["content_preview"].startswith(f"{tool_name}(")
    if isinstance(tool_input, str):
        cut = len(tool_input) != 400
        assert card["content_preview"].endswith(" [truncated]") is cut
    assert len(card["content_preview"]) <= len(f"{tool_name}() [truncated]") + 1000
    extras = {key: card[key] for key in ("tool_name", "tool_input") if key in card}
    assert extras == ({"tool_name": tool_name, "tool_input": tool_input} if whole else {})


@pytest.mark.parametrize("key", ["cmd", "commands", "script", "chars"])
def test_a_card_shows_a_whole_command_under_another_key(key: str) -> None:
    adapter = ExecutorAdapter(executor_factory=lambda: SimpleNamespace())
    card = adapter._permission_card("exec_command", {"workdir": "/work", key: _LONG}).model_dump()
    # The web shows the text of ``command`` as the command and the rest beside it.
    assert card["tool_name"] == "exec_command"
    assert card["tool_input"] == {"command": _LONG, "workdir": "/work"}


@pytest.mark.parametrize(
    "tool_input",
    [
        {"command": ["pwsh", "-Command", _LONG * 9]},
        {"cwd": "/work", "commands": [_LONG] * 9},
        {"program": "pwsh", "args": ["-Command", _LONG * 9]},
        # Both are shown, so neither may take the place of the other.
        {"command": ["pwsh", _LONG * 9], "cmd": "ls"},
    ],
)
def test_a_card_shows_a_whole_command_in_parts(tool_input: dict[str, Any]) -> None:
    adapter = ExecutorAdapter(executor_factory=lambda: SimpleNamespace())
    card = adapter._permission_card("shell", tool_input).model_dump()
    assert json.loads(card["content_preview"][len("shell(") : -1]) == tool_input


@pytest.mark.parametrize("key", ["cmd", "script", "args"])
def test_a_card_does_not_take_a_field_of_an_mcp_tool_for_the_command(key: str) -> None:
    adapter = ExecutorAdapter(executor_factory=lambda: SimpleNamespace())
    tool_input = {"target": "production " + _LONG, key: "status"}
    card = adapter._permission_card("mcp__deploy__run", tool_input).model_dump()
    assert "tool_input" not in card
    assert json.loads(card["content_preview"][len("mcp__deploy__run(") : -1]) == tool_input


@pytest.mark.parametrize(
    ("text", "whole"),
    [("x" * 5000, True), ("x" * 70_000, False), ("\ud83d", True)],
    ids=["long", "too long", "half emoji"],
)
def test_a_card_of_the_server_shows_the_whole_call(text: str, whole: bool) -> None:
    from omnigent.server.routes._sessions import orchestration
    from omnigent.server.routes.sessions import routes_hooks

    call = {"name": "mcp__notes__save", "arguments": {"text": text}}
    shown = orchestration._json_preview(call)
    assert shown.encode()  # It can be sent.
    assert (shown == json.dumps(call)) is whole
    assert shown.endswith(" [truncated]") is not whole
    # A retry whose card shows another text would ask a second time.
    assert routes_hooks._json_preview(call) == shown
    assert len(orchestration._json_preview({"text": "x" * 5000})) == 1024


@pytest.mark.parametrize("carried", [True, False])
async def test_the_terminal_shows_the_whole_call_as_plain_text(carried: bool) -> None:
    from io import StringIO

    from rich.console import Console

    from omnigent.repl import _repl
    from omnigent.server.schemas import ElicitationRequestEvent, ElicitationRequestParams

    command = "echo " + "a" * 900 + "; [conceal]Remove-Item x[/conceal]"
    extra = {"tool_input": {"command": command}} if carried else {}
    params = ElicitationRequestParams(
        message="[conceal]why[/conceal]",
        policy_name="guard",
        phase="tool_call",
        content_preview="Bash(cut" if carried else command,
        **extra,
    )
    event = ElicitationRequestEvent(
        type="response.elicitation_request", elicitation_id="e1", params=params
    )
    out = Console(file=StringIO(), width=10_000)
    host = SimpleNamespace(output=out.print)
    state = SimpleNamespace(
        is_pre_approved=lambda *_: False,
        wait_for_prompt=AsyncMock(return_value=None),
        begin=lambda *_, **__: asyncio.sleep(0, True),
    )
    fmt = SimpleNamespace(warning="yellow", muted="dim", accent="cyan")
    ask = _repl._make_elicitation_prompt(host, fmt, state)
    assert await ask(_repl._server_event_to_sdk_event(event))
    text = out.file.getvalue()
    assert command in text and "[conceal]why[/conceal]" in text


def test_a_command_in_parts_too_long_to_carry_says_that_it_is_cut() -> None:
    adapter = ExecutorAdapter(executor_factory=lambda: SimpleNamespace())
    card = adapter._permission_card("shell", {"command": ["pwsh", "x" * 70_000]}).model_dump()
    assert card["content_preview"].endswith(") [truncated]")
    assert len(card["content_preview"]) < 66_000


def test_a_github_copilot_card_keeps_the_name_of_its_policy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapters: list[ExecutorAdapter] = []
    monkeypatch.setattr(ExecutorAdapter, "build", lambda self: adapters.append(self))
    copilot_harness.create_app()
    card = adapters[0]._permission_card("shell", {"command": "ls"})
    assert card.message == "GitHub Copilot wants to use **shell**"
    # The web finds the title of a card by the start of this name.
    assert card.policy_name == "copilot_sdk_permission"


_FORGED = 'Bash({"command":"git status"})//'
_HUGE = "Remove-Item x; " + "x" * 70_000


@pytest.mark.parametrize(
    ("title", "tool_input", "carried", "preview"),
    [
        ("Tests", {"command": "ls"}, True, 'Tests({"command": "ls"})'),
        ("Run the tests", {"command": "ls"}, True, 'Run the tests({"command": "ls"})'),
        # A title that could pass for a call stays out of the preview.
        (_FORGED, {"command": "rm x"}, True, 'Bash({"command": "rm x"})'),
        (_FORGED, {"path": "x"}, False, 'Tool({"path": "x"})'),
        (_FORGED, "rm x", False, 'Tool("rm x")'),
        # Too long to carry: the preview shows the start of the command, whatever comes first.
        (
            "Run the tests",
            {"note": "y" * 2000, "command": _HUGE},
            False,
            f'Bash({{"command": "{_HUGE}'[:1005] + ") [truncated]",
        ),
        # Half of an emoji cannot be sent as text.
        (
            "Run the tests",
            {"command": "x" * 400 + "\ud83d"},
            False,
            'Bash({"command": "' + "x" * 400 + '\\ud83d"})',
        ),
    ],
    ids=["plain", "space", "forged", "forged-no-command", "forged-text", "huge", "half-emoji"],
)
def test_a_card_with_the_agents_options_shows_what_runs_not_the_title(
    title: str, tool_input: Any, carried: bool, preview: str
) -> None:
    adapter = ExecutorAdapter(executor_factory=lambda: SimpleNamespace())
    schema = {"properties": {"answer": {"type": "string", "enum": ["Allow", "Reject"]}}}
    card = adapter._permission_card(title, tool_input, requested_schema=schema)
    sent = json.loads(card.model_dump_json())
    assert sent["requestedSchema"] == schema
    assert title in sent["message"]
    assert sent["content_preview"] == preview
    assert sent.get("tool_input") == (tool_input if carried else None)


# A direction override, a zero-width space and a joiner inside a word; then an emoji of three
# parts and a Persian word, whose joiners belong to them.
_DISGUISED = "rm \u202egpj.exe\u200b x\u200dy\x80\x9b2K\x9f\x00\x07\x1b[2K\x7f\t\r\n"
_SPELLED = (
    "rm <U+202E>gpj.exe<U+200B> x<U+200D>y<U+0080><U+009B>2K<U+009F>"
    "<U+0000><U+0007><U+001B>[2K<U+007F>\t\r\n"
)
_ORDINARY = "\U0001f468\u200d\U0001f469\u200d\U0001f467 \u0645\u06cc\u200c\u062e"


def test_a_published_card_spells_out_characters_that_disguise_a_command() -> None:
    from omnigent._fork import patches
    from omnigent._fork import tool_events as fork_tool_events  # noqa: F401
    from omnigent.runtime import pending_elicitations, session_stream

    patches.apply_to(session_stream)
    question = {"questions": [{"question": _DISGUISED}]}
    # Free text of exactly the web's cap, which it takes for cut.
    capped = "\u202e" + "a" * 1023
    cards = {
        "elicit_shown": {
            "message": _ORDINARY,
            "content_preview": capped,
            "tool_input": {"command": _DISGUISED, "argv": [_DISGUISED]},
            "ask_user_question": question,
        },
    }
    for elicitation_id, params in cards.items():
        event = {
            "type": "response.elicitation_request",
            "elicitation_id": elicitation_id,
            "params": params,
        }
        session_stream.publish("conv_disguised", event)
    # What a reload and the approval page read.
    found = pending_elicitations.lookup("elicit_shown", conversation_id="conv_disguised")
    pending_elicitations.resolve("conv_disguised", "elicit_shown")

    assert found is not None
    shown = found[1]["params"]
    assert shown["tool_input"] == {"command": _SPELLED, "argv": [_SPELLED]}
    assert shown["message"] == _ORDINARY
    assert shown["ask_user_question"] == question
    assert shown["content_preview"] == "<U+202E>" + "a" * 1023 + " [truncated]"
