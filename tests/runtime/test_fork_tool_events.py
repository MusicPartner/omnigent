"""The tool-event contract: registries, one evaluation per call, port and platform dialect."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from omnigent import _platform
from omnigent.inner.windows_tool_dialect import WindowsShellDialect
from omnigent.runtime import tool_events
from omnigent.runtime.tool_events import (
    AskDisposition,
    BridgePort,
    EvaluatedToolCalls,
    PolicyToolCall,
    ToolCallEvent,
    ToolResultEvent,
    apply_dialects,
    ask_disposition,
    evaluate_tool_call,
)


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


def _port(evaluator: _Evaluator, *, approve: bool = True) -> BridgePort:
    async def approval(name: str, arguments: dict[str, object]) -> bool:
        return approve

    async def echo(*args: Any) -> Any:
        return args[-1]

    return BridgePort(evaluate=evaluator, approve=approval, ask=echo, form=echo)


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

    result = SimpleNamespace(reason="r", ask_kind=None)
    tool_events.register_ask_disposition(Provider("leaves", None))
    tool_events.register_ask_disposition(Provider("first", AskDisposition("no")))
    tool_events.register_ask_disposition(Provider("second", AskDisposition("never")))
    assert ask_disposition(None, None, "tool", result, "tool_call") == AskDisposition("no")  # type: ignore[arg-type]


def test_an_ask_without_a_disposition_shows_its_card() -> None:
    result = SimpleNamespace(reason="r", ask_kind=None)
    assert ask_disposition(None, None, "tool", result, "tool_call") is None  # type: ignore[arg-type]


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


def test_the_bounded_cache_forgets_the_oldest_call(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tool_events, "_MAX_REMEMBERED_CALLS", 2)
    evaluated = EvaluatedToolCalls()
    for call_id in ("a", "b", "c"):
        evaluated.claim(call_id)
    assert [evaluated.seen(call_id) for call_id in ("a", "b", "c")] == [False, True, True]


async def test_the_port_names_a_call_by_its_vocabulary_then_the_dialect() -> None:
    class Vocabulary:
        harness = "copilot"
        decline_cancels_turn = False

        def policy_call(self, event: ToolCallEvent) -> PolicyToolCall:
            return PolicyToolCall("shell", dict(event.arguments))

    class Dialect:
        id = "upper"

        def normalise(self, event: ToolCallEvent, call: PolicyToolCall) -> PolicyToolCall:
            return PolicyToolCall(call.name.upper(), call.arguments)

    tool_events.register_vocabulary(Vocabulary())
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
    class Vocabulary:
        harness = "copilot"
        decline_cancels_turn = bool(vocabulary_cancels)

        def policy_call(self, event: ToolCallEvent) -> PolicyToolCall:
            return PolicyToolCall(event.vendor_name, dict(event.arguments))

    if vocabulary_cancels is not None:
        tool_events.register_vocabulary(Vocabulary())
    declined = await _port(_Evaluator(), approve=False).permission(_event())
    assert declined.outcome == "reject"
    assert declined.cancel_turn is (vocabulary_cancels is not False)


async def test_the_result_phase_fails_open_and_the_port_forwards_questions() -> None:
    port = _port(_Evaluator(fail=True))
    decision = await port.tool_result(ToolResultEvent("copilot", "call_1", "shell", "out"))
    assert decision.action == "allow"
    assert await port.ask_question({"questions": []}) == {"questions": []}
    assert await port.form_elicitation("server", {"message": "m"}) == {"message": "m"}


@pytest.mark.parametrize(
    "is_windows,event,call,expected",
    [
        (True, _event(), PolicyToolCall("shell", {}), "PowerShell"),
        (False, _event(), PolicyToolCall("shell", {}), "shell"),
        (True, _event(vendor_kind="read"), PolicyToolCall("view", {}), "view"),
        (
            True,
            _event(harness="acp", vendor_kind="execute"),
            PolicyToolCall("Remove-Item x", {"command": "Remove-Item x"}),
            "PowerShell",
        ),
        (
            False,
            _event(harness="acp", vendor_kind="execute"),
            PolicyToolCall("Remove-Item x", {"command": "Remove-Item x"}),
            "Remove-Item x",
        ),
        (
            True,
            _event(harness="acp", vendor_kind="execute"),
            PolicyToolCall("Remove-Item x", {}),
            "Remove-Item x",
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
