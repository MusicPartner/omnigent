"""An agent without a terminal hears why its question got no answer in an unwatched session.

Covers ``omnigent.inner.unwatched_answer`` and each harness that passes the answer on.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from omnigent._fork import patches, unattended
from omnigent.inner import acp_question_tool, codex_sdk_question
from omnigent.inner.acp_executor import AcpAgentConfig, AcpExecutor
from omnigent.inner.acp_policy_feedback import wrap_permission_outcome
from omnigent.inner.claude_sdk_executor import ClaudeSDKExecutor
from omnigent.inner.codex_sdk_async_question import AsyncQuestions
from omnigent.inner.copilot_executor import CopilotExecutor
from omnigent.inner.unwatched_answer import UnwatchedAnswer
from omnigent.runtime.harnesses._executor_adapter import ExecutorAdapter
from omnigent.runtime.tool_events import install_port
from omnigent.server.schemas import ElicitationResult
from tests.inner.test_codex_sdk_async_question import ASYNC_FRAME

patches.install()

_NOBODY = unattended._NOBODY_WATCHES
_DISMISSED = "The user dismissed the question without answering."
_REFUSED = ElicitationResult(action="cancel", content={"unattended_rejection": _NOBODY})
_QUESTION = {
    "question": "Which?",
    "options": [{"label": "A"}, {"label": "B"}],
    "multiSelect": False,
}
_INPUT: dict[str, Any] = {"questions": [_QUESTION]}


def _adapter(*results: ElicitationResult, executor: Any = None) -> ExecutorAdapter:
    """An adapter in a turn whose cards get *results*, one after the other."""
    answers = iter(results)

    async def next_answer(*_args: object) -> ElicitationResult:
        return next(answers)

    class _Turn:
        response_id = "resp_1"
        # As ``TurnContext.elicit`` is patched in the harness process.
        elicit = unattended._note_unattended_answer(next_answer, None)

    adapter = ExecutorAdapter(executor_factory=lambda: executor)
    adapter._current_ctx = _Turn()  # type: ignore[assignment]
    return adapter


async def test_the_answer_says_that_nobody_watches_and_only_then() -> None:
    dismissed = ElicitationResult(action="cancel")
    accepted = ElicitationResult(action="accept", content={"Which?": "B"})
    ask = _adapter(_REFUSED, dismissed, _REFUSED, accepted)._stable_ask_question_handler

    assert await ask(_INPUT) == _NOBODY
    assert await ask(_INPUT) == _DISMISSED
    assert await ask(_INPUT) == _NOBODY
    # This one shows no card, so it must not repeat the reason of the one before.
    assert "nothing was shown" in str(await ask({"questions": []}))
    assert await ask(_INPUT) == {**_INPUT, "answers": {"Which?": "B"}}


async def test_the_next_permission_request_does_not_get_the_reason_of_a_question() -> None:
    await _adapter(_REFUSED)._stable_ask_question_handler(_INPUT)

    outcome = wrap_permission_outcome(lambda *_a, **_kw: {"plain": True}, AcpExecutor)

    assert outcome({}, allow=False) == {"plain": True}


async def test_claude_sdk() -> None:
    executor = ClaudeSDKExecutor()
    executor._ask_question_handler = _adapter(_REFUSED)._stable_ask_question_handler
    sdk: Any = SimpleNamespace(HookMatcher=SimpleNamespace)
    options: Any = SimpleNamespace(hooks=None)
    executor._install_ask_user_question_hook(sdk, options)
    (matcher,) = options.hooks["PreToolUse"]

    answer = await matcher.hooks[0]({"tool_input": _INPUT}, None, {})

    assert answer["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert answer["hookSpecificOutput"]["permissionDecisionReason"] == _NOBODY


@pytest.mark.parametrize("choices", [["A", "B"], []], ids=["choices", "free-text"])
async def test_copilot_sdk(choices: list[str]) -> None:
    executor = CopilotExecutor()
    adapter = _adapter(_REFUSED)
    executor._ask_question_handler = adapter._stable_ask_question_handler
    executor._form_elicitation_handler = adapter._stable_form_elicitation_handler

    answer = await executor._sdk.on_user_input_request(
        {"question": "Which?", "choices": choices}, {"session_id": "s"}
    )

    assert answer["answer"] == _NOBODY


async def test_codex_sdk() -> None:
    """Codex takes nothing but answers, so the reason is the answer to each question."""
    sent: list[dict[str, Any]] = []

    async def send(frame: dict[str, Any]) -> None:
        sent.append(frame)

    handler = _adapter(_REFUSED)._stable_ask_question_handler
    owner = SimpleNamespace(_ask_question_handler=handler)
    session = SimpleNamespace(_send_message=send, **{codex_sdk_question._OWNER_ATTR: owner})
    params = {"questions": [{"id": "q1", **_QUESTION}, {"id": "q2", "question": "Why?"}]}

    await codex_sdk_question.answer_user_input(session, {"id": 7, "params": params})

    told = {"answers": [_NOBODY]}
    assert sent == [{"id": 7, "result": {"answers": {"q1": told, "q2": told}}}]


async def test_an_async_question_of_codex_starts_no_turn_for_it() -> None:
    """The model did not wait for the answer, and a turn to say there is none costs money."""

    async def handler(_tool_input: object) -> str:
        return UnwatchedAnswer(_NOBODY)

    questions = AsyncQuestions(SimpleNamespace(_ask_question_handler=handler))
    questions.observe(ASYNC_FRAME)

    assert await questions.collect() == []


async def test_acp() -> None:
    executor = AcpExecutor(AcpAgentConfig(command="copilot --acp"))
    install_port(_adapter(_REFUSED, executor=executor), executor)

    assert await acp_question_tool.ask_user_question(executor, _INPUT) == {"result": _NOBODY}
