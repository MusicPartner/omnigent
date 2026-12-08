"""Codex SDK turns tell the model to ask questions through the question tool."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from omnigent._fork.codex_sdk_question import USER_QUESTION_TOOL_INSTRUCTION
from omnigent.inner.codex_executor import CodexExecutor
from omnigent.runtime.harnesses._executor_adapter import with_question_tool_instruction
from tests.inner.test_codex_sdk_thread_question_config import _thread_start_params


def test_instruction_names_the_codex_and_claude_question_tools() -> None:
    assert "request_user_input" in USER_QUESTION_TOOL_INSTRUCTION
    assert "AskUserQuestion" in USER_QUESTION_TOOL_INSTRUCTION
    assert "instead of writing" in USER_QUESTION_TOOL_INSTRUCTION


def test_codex_executor_gets_the_instruction_after_author_text() -> None:
    result = with_question_tool_instruction(CodexExecutor.__new__(CodexExecutor), "Be brief.")
    assert result == f"Be brief.\n\n{USER_QUESTION_TOOL_INSTRUCTION}"


def test_empty_prompt_becomes_the_instruction_alone() -> None:
    assert (
        with_question_tool_instruction(SimpleNamespace(exposes_question_tool=True), "")
        == USER_QUESTION_TOOL_INSTRUCTION
    )


def test_other_executors_keep_their_prompt() -> None:
    assert with_question_tool_instruction(SimpleNamespace(), "Be brief.") == "Be brief."


def test_thread_still_enables_the_question_tool() -> None:
    params = asyncio.run(_thread_start_params(tools=[], disable_native_tools=False))
    assert params["config"]["features.default_mode_request_user_input"] is True
