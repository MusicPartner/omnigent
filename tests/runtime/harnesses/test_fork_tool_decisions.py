"""Whether a tool call runs: every harness gate, by policy verdict, permission mode and reviewer.

Each gate runs inside a real adapter turn, so the bridges are the ones production installs.
The table pins today's behaviour, including the cells that allow a call nobody reviewed;
such a cell may turn into a refusal, never the other way round.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from omnigent.inner import acp_copilot_policy_hook as acp_hook
from omnigent.inner.acp_executor import AcpAgentConfig, AcpExecutor
from omnigent.inner.acp_question_tool import ask_user_question
from omnigent.inner.claude_sdk_executor import ClaudeSDKExecutor
from omnigent.inner.codex_executor import CodexExecutor
from omnigent.inner.codex_sdk_policy_hook import CodexPolicyGate
from omnigent.inner.copilot_executor import CopilotExecutor
from omnigent.inner.copilot_tool_hook import build_pre_tool_use_hook
from omnigent.inner.executor import TurnComplete
from omnigent.runtime.harnesses._executor_adapter import ExecutorAdapter
from omnigent.runtime.harnesses._scaffold import TurnContext
from omnigent.runtime.tool_events import EvaluatedToolCalls, tool_event_port
from omnigent.server.schemas import CreateResponseRequest, ElicitationResult
from tests.inner.test_copilot_executor import _install_fake_copilot, _perm_request

_ARGS = {"command": "ls"}
_Gate = Callable[[Any], Awaitable[bool | str]]


async def _copilot(executor: CopilotExecutor) -> bool:
    request = _perm_request("shell", fullCommandText="ls")
    return "approve" in (await executor._on_permission_request(request, {})).kind


async def _copilot_hook(executor: CopilotExecutor) -> bool | str:
    call = {"toolName": "bash", "toolArgs": _ARGS, "toolCallId": "c"}
    output = await executor._sdk.pre_tool_use_hook(call, {})
    return {None: True, "deny": False}.get(output and output["permissionDecision"], "C")


async def _acp(executor: AcpExecutor) -> bool:
    call = {"toolCallId": "c", "title": "ls", "kind": "execute", "rawInput": _ARGS}
    options = [{"optionId": "one", "name": "Allow", "kind": "allow_once"}]
    return (await executor._decide_permission({"toolCall": call, "options": options}))[0]


async def _acp_read_only(executor: AcpExecutor) -> bool:
    """A read the CLI asks about only because the policy hook made it ask."""
    setattr(executor, acp_hook._HOOK_PATH_ATTR, Path("hook.json"))
    call = {"title": f"view: {acp_hook.HOOK_REASON}", "kind": "read", "rawInput": {"path": "a"}}
    return (await executor._decide_permission({"toolCall": call}))[0]


async def _acp_question(executor: AcpExecutor) -> bool:
    question = {"question": "Which?", "options": [{"label": "A"}]}
    return "answers" in await ask_user_question(executor, {"questions": [question]})


async def _codex(executor: CodexExecutor) -> bool:
    payload = {"tool_name": "Bash", "tool_input": _ARGS}
    return await CodexPolicyGate(executor).decide(payload) is None


async def _claude(executor: ClaudeSDKExecutor) -> bool:
    result = await executor._can_use_tool_gate("Bash", _ARGS, SimpleNamespace())
    return type(result).__name__ == "PermissionResultAllow"


def _acp_executor(permission_mode: str = "auto") -> AcpExecutor:
    return AcpExecutor(AcpAgentConfig(command="agent --acp", permission_mode=permission_mode))


def _acp_bypass() -> AcpExecutor:
    return _acp_executor("bypassPermissions")


# ``EMPTY`` and ``NONE`` are verdicts that name no action.
_VERDICTS = (
    *("ALLOW", "DENY", "ASK", "UNKNOWN", "error", "absent"),
    *("UNSPECIFIED", "EMPTY", "NONE"),
)
_NAMELESS = {"EMPTY": "", "NONE": None}
_REVIEWERS = ("accept", "decline", "missing")
# Per verdict, one letter per reviewer. Without a card: A allowed, D refused, R raised. On a
# card: a allowed, d refused and the turn goes on, x refused and the turn ends. C: the hook
# makes Copilot send the permission request of the "copilot" rows.
_TABLE: dict[str, tuple[Callable[[], Any], _Gate, str]] = {
    "copilot": (
        lambda: CopilotExecutor(github_token="t"),
        _copilot,
        "adA DDD adD DDD RRR adA adA DDD DDD",
    ),
    "copilot bypassPermissions": (
        lambda: CopilotExecutor(github_token="t"),
        _copilot,
        "AAA DDD adD DDD RRR AAA AAA DDD DDD",
    ),
    "copilot manual": (
        lambda: CopilotExecutor(github_token="t"),
        _copilot,
        "adD DDD adD DDD RRR adD adD DDD DDD",
    ),
    "copilot-hook": (
        lambda: CopilotExecutor(github_token="t"),
        _copilot_hook,
        "AAA DDD CCC DDD DDD AAA AAA DDD DDD",
    ),
    "acp": (_acp_executor, _acp, "axA DDD axD axD axD axA axA axD axD"),
    "acp bypassPermissions": (_acp_bypass, _acp, "AAA DDD axD axD axD AAA AAA axD axD"),
    "acp read-only": (_acp_executor, _acp_read_only, "AAA DDD axD axD axD axA AAA axD axD"),
    "acp read-only bypassPermissions": (
        _acp_bypass,
        _acp_read_only,
        "AAA DDD axD axD axD AAA AAA axD axD",
    ),
    "acp question": (_acp_executor, _acp_question, "adD DDD adD adD adD adD adD adD adD"),
    "codex": (
        lambda: CodexExecutor(codex_path="codex"),
        _codex,
        "AAA DDD axD DDD DDD DDD AAA DDD DDD",
    ),
    "claude-sdk": (ClaudeSDKExecutor, _claude, "axA DDD axD DDD RRR axA axA DDD DDD"),
}


async def _decide(executor: Any, gate: _Gate, verdict: str, reviewer: str) -> str:
    cards = 0
    outcome = ""

    async def elicit(_elicitation_id: str, params: Any) -> ElicitationResult:
        nonlocal cards
        cards += 1
        asked = params.model_dump().get("ask_user_question")
        content = {"Which?": "A"} if asked else {"answer": "Allow"}
        accepted = reviewer == "accept"
        return ElicitationResult(action=reviewer, content=content if accepted else None)

    async def evaluate_policy(*_args: Any) -> Any:
        if verdict == "error":
            raise RuntimeError("policy down")
        action = _NAMELESS.get(verdict, f"POLICY_ACTION_{verdict}")
        return SimpleNamespace(action=action, reason="why", data=None)

    async def run_turn(*_args: Any, **_kwargs: Any) -> Any:
        nonlocal outcome
        if verdict == "absent":
            executor._policy_evaluator = None
        if reviewer == "missing":
            executor._elicitation_handler = executor._elicitation_choice_handler = None
            tool_event_port(executor).question_bridge = None
        try:
            answer = await gate(executor)
            outcome = answer if isinstance(answer, str) else "A" if answer else "D"
        except RuntimeError:
            outcome = "R"
        yield TurnComplete(response="ok")

    executor.run_turn = run_turn
    ctx = TurnContext("resp", asyncio.Queue(), asyncio.Event())
    ctx.elicit = elicit  # type: ignore[method-assign]
    ctx.evaluate_policy = evaluate_policy  # type: ignore[method-assign]
    await ExecutorAdapter(executor_factory=lambda: executor).run_turn(
        CreateResponseRequest(model="agent", input="hi"), ctx
    )
    if not cards:
        return outcome
    return "x" if ctx.cancelled.is_set() else outcome.lower()


@pytest.mark.parametrize("harness", _TABLE)
async def test_tool_decisions(harness: str, monkeypatch: pytest.MonkeyPatch) -> None:
    _install_fake_copilot(monkeypatch)
    monkeypatch.setattr(acp_hook, "hook_tampering", lambda *_args, **_kwargs: None)
    monkeypatch.setenv("HARNESS_COPILOT_PERMISSION_MODE", harness.partition(" ")[2])
    create, gate, expected = _TABLE[harness]
    decided = [
        "".join([await _decide(create(), gate, verdict, reviewer) for reviewer in _REVIEWERS])
        for verdict in _VERDICTS
    ]
    assert dict(zip(_VERDICTS, decided, strict=True)) == dict(
        zip(_VERDICTS, expected.split(), strict=True)
    )


@pytest.mark.parametrize(
    "verdict,reason,codex,copilot",
    [
        ("DENY", "why", "why", "Denied by Omnigent policy: why"),
        (
            "DENY",
            None,
            "Denied by Omnigent policy (POLICY_ACTION_DENY).",
            "Denied by Omnigent policy: blocked by policy",
        ),
        ("ASK", "why", "why", "why"),
        ("ASK", None, "Approval required by Omnigent policy", "blocked by policy"),
        (
            "UNKNOWN",
            None,
            "Denied by Omnigent policy (POLICY_ACTION_UNKNOWN).",
            "Denied by Omnigent policy: blocked by policy",
        ),
        (
            "error",
            None,
            "Detail: the policy evaluation failed",
            "Denied by Omnigent policy: policy check failed",
        ),
        ("absent", None, "Detail: no policy evaluator is wired", None),
    ],
)
async def test_the_reason_a_refused_call_gives_the_model(
    verdict: str, reason: str | None, codex: str, copilot: str | None
) -> None:
    async def evaluate(_phase: str, _data: dict[str, object]) -> object:
        if verdict == "error":
            raise RuntimeError("policy down")
        return SimpleNamespace(action=f"POLICY_ACTION_{verdict}", reason=reason)

    evaluator = None if verdict == "absent" else evaluate
    gate = CodexPolicyGate(SimpleNamespace(_policy_evaluator=evaluator))
    refused: Any = await gate.decide({"tool_name": "Bash", "tool_input": _ARGS})
    assert refused["hookSpecificOutput"]["permissionDecisionReason"].endswith(codex)

    hook = build_pre_tool_use_hook(lambda: evaluator, frozenset, EvaluatedToolCalls())
    output = await hook({"toolName": "bash", "toolArgs": _ARGS}, {})
    assert (output and output["permissionDecisionReason"]) == copilot
