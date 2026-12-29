"""A new Copilot or ACP session gets the tool calls and results of its conversation."""

from __future__ import annotations

from typing import Any

import pytest

from omnigent._fork import copilot_history
from omnigent._fork.copilot_history import with_tool_details
from omnigent.inner.acp_executor import AcpAgentConfig, AcpExecutor
from omnigent.inner.copilot_executor import CopilotExecutor, _build_copilot_prompt
from omnigent.inner.copilot_sdk_session import with_file_text
from omnigent.runtime.harnesses._executor_adapter import _translate_input_to_messages

_HISTORY = [
    {"type": "message", "role": "user", "content": "Read it"},
    {
        "type": "function_call",
        "call_id": "c1",
        "name": "view",
        "arguments": '{"path": "a.txt"}',
    },
    {"type": "function_call_output", "call_id": "c1", "output": "the text of a.txt"},
    {"type": "message", "role": "assistant", "content": "Done."},
    {"type": "message", "role": "user", "content": "And now?"},
]


def _messages(executor: Any) -> list[Any]:
    return _translate_input_to_messages(
        _HISTORY, include_tool_history=executor.replays_tool_history()
    )


@pytest.mark.parametrize("harness", ["copilot", "acp"])
def test_the_text_of_a_new_session_holds_what_the_tools_did(harness: str) -> None:
    if harness == "copilot":
        messages = with_file_text(_messages(CopilotExecutor(github_token="fixture-token")))
        text = _build_copilot_prompt(messages, is_first_turn=True)
        assert _build_copilot_prompt(messages, is_first_turn=False) == "And now?"
    else:
        messages = _messages(AcpExecutor(AcpAgentConfig(command="some-agent")))
        text = AcpExecutor._history_prefix(with_tool_details(messages[:-1]))
    assert 'tool call: {"tool": "view", "args": {"path": "a.txt"}}' in text
    assert "tool result: the text of a.txt" in text


def test_the_oldest_tool_details_give_way_and_the_words_stay(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(copilot_history, "_MAX_TOOL_BYTES", 10)
    result = {"role": "tool_result"}
    messages = [
        {"role": "user", "content": "a long question that counts for nothing"},
        {**result, "content": "1"},
        {**result, "content": "too long to fit"},
        {"role": "assistant", "content": "an answer"},
        {**result, "content": "newest"},
    ]
    assert with_tool_details(messages) == [messages[0], messages[3], messages[4]]
