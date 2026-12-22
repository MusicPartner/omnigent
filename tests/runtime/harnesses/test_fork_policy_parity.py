"""What the runtime adapter gives each harness: declines, fail modes and the question card."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from omnigent.inner.acp_executor import AcpExecutor
from omnigent.inner.claude_sdk_executor import ClaudeSDKExecutor
from omnigent.inner.codex_executor import CodexExecutor
from omnigent.inner.copilot_executor import CopilotExecutor
from omnigent.inner.executor import Executor, TurnComplete
from omnigent.policies.types import FAIL_CLOSED_PHASES
from omnigent.runtime.harnesses._executor_adapter import ExecutorAdapter
from omnigent.runtime.harnesses._scaffold import TurnContext
from omnigent.runtime.tool_events import QUESTION_TOOL_INSTRUCTION
from omnigent.server.schemas import CreateResponseRequest, ElicitationResult


@pytest.mark.parametrize(
    ("executor_type", "cancels_turn"),
    [
        (AcpExecutor, True),
        (ClaudeSDKExecutor, True),
        (CodexExecutor, True),
        (CopilotExecutor, False),
    ],
)
async def test_a_declined_card_ends_the_turn_except_on_the_copilot_sdk(
    executor_type: type[Executor], cancels_turn: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def decline(*_args: Any) -> ElicitationResult:
        return ElicitationResult(action="decline")

    adapter = ExecutorAdapter(executor_factory=lambda: executor_type.__new__(executor_type))
    adapter._executor = executor_type.__new__(executor_type)
    ctx = TurnContext("resp_decline", asyncio.Queue(), asyncio.Event())
    monkeypatch.setattr(ctx, "elicit", decline)
    adapter._current_ctx = ctx

    assert await adapter._stable_elicitation_handler("shell", {"command": "ls"}) is False
    assert ctx.cancelled.is_set() is cancels_turn


async def test_only_the_tool_call_and_request_phases_fail_closed() -> None:
    assert FAIL_CLOSED_PHASES == ("PHASE_TOOL_CALL", "PHASE_REQUEST")
    adapter = ExecutorAdapter(executor_factory=lambda: CodexExecutor.__new__(CodexExecutor))
    actions = {
        phase: (await adapter._stable_policy_evaluator(phase, {})).action
        for phase in (*FAIL_CLOSED_PHASES, "PHASE_TOOL_RESULT", "PHASE_LLM_REQUEST")
    }
    assert actions == {
        "PHASE_TOOL_CALL": "POLICY_ACTION_DENY",
        "PHASE_REQUEST": "POLICY_ACTION_DENY",
        "PHASE_TOOL_RESULT": "POLICY_ACTION_ALLOW",
        "PHASE_LLM_REQUEST": "POLICY_ACTION_ALLOW",
    }


async def test_a_codex_turn_gets_the_question_card_and_its_instruction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prompts: list[str] = []

    async def run_turn(self: Any, *, system_prompt: str, **_kwargs: Any) -> Any:
        prompts.append(system_prompt)
        yield TurnComplete(response="ok")

    monkeypatch.setattr(CodexExecutor, "run_turn", run_turn)
    executor = CodexExecutor.__new__(CodexExecutor)
    adapter = ExecutorAdapter(executor_factory=lambda: executor)
    ctx = TurnContext("resp_question", asyncio.Queue(), asyncio.Event())
    request = CreateResponseRequest(model="agent", input="hi", instructions="Be brief.")
    await adapter.run_turn(request, ctx)

    assert executor._ask_question_handler == adapter._stable_ask_question_handler
    assert CodexExecutor._ask_question_handler is None
    assert prompts == [f"Be brief.\n\n{QUESTION_TOOL_INSTRUCTION}"]
