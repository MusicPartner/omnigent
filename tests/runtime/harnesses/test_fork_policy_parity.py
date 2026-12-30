"""What the runtime adapter gives each harness: declines, fail modes and the question card."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from omnigent.inner.acp_executor import AcpExecutor
from omnigent.inner.claude_native_executor import ClaudeNativeExecutor
from omnigent.inner.claude_sdk_executor import ClaudeSDKExecutor
from omnigent.inner.codex_executor import CodexExecutor
from omnigent.inner.copilot_executor import CopilotExecutor
from omnigent.inner.copilot_native_executor import CopilotNativeExecutor
from omnigent.inner.executor import Executor, TurnComplete
from omnigent.policies.types import FAIL_CLOSED_PHASES
from omnigent.runtime.harnesses._executor_adapter import ExecutorAdapter
from omnigent.runtime.harnesses._scaffold import TurnContext
from omnigent.runtime.tool_events import QUESTION_TOOL_INSTRUCTION, install_port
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
    card_ids: list[str] = []

    async def decline(elicitation_id: str, _params: Any) -> ElicitationResult:
        card_ids.append(elicitation_id)
        return ElicitationResult(action="decline")

    executor = executor_type.__new__(executor_type)
    adapter = ExecutorAdapter(executor_factory=lambda: executor)
    install_port(adapter, executor)
    review = getattr(executor, "_elicitation_handler", adapter._stable_elicitation_handler)
    ctx = TurnContext("resp_decline", asyncio.Queue(), asyncio.Event())
    monkeypatch.setattr(ctx, "elicit", decline)
    adapter._current_ctx = ctx

    assert await review("shell", {"command": "ls"}) is False
    assert ctx.cancelled.is_set() is cancels_turn
    # The runner spares the turn for a declined card with this id prefix only.
    assert card_ids[0].startswith("elicit_copilot_permission_") is not cancels_turn


@pytest.mark.parametrize("executor_type", [ClaudeNativeExecutor, CopilotNativeExecutor])
def test_a_declined_card_does_not_stop_the_turn_of_a_terminal(
    executor_type: type[Executor],
) -> None:
    """The runner interrupts the worker, whose own turn ended when the message was typed."""
    assert executor_type.interrupt_session is Executor.interrupt_session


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
    executor = CodexExecutor(codex_path="codex")
    adapter = ExecutorAdapter(executor_factory=lambda: executor)
    ctx = TurnContext("resp_question", asyncio.Queue(), asyncio.Event())
    request = CreateResponseRequest(model="agent", input="hi", instructions="Be brief.")
    await adapter.run_turn(request, ctx)

    assert executor._form_elicitation_handler == adapter._stable_form_elicitation_handler
    assert prompts == [f"Be brief.\n\n{QUESTION_TOOL_INSTRUCTION}"]
