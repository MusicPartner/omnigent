"""What the chat shows of an ACP agent's tool calls and context, over the executor's own reader."""

from __future__ import annotations

from typing import Any

import pytest

from omnigent.inner.acp_executor import AcpAgentConfig, AcpExecutor
from omnigent.inner.executor import ToolCallRequest


def _executor(command: str = "copilot --acp") -> AcpExecutor:
    return AcpExecutor(AcpAgentConfig(command=command))


def _announce(executor: AcpExecutor, kind: str, raw: object) -> ToolCallRequest:
    call = {"toolCallId": "c1", "title": "Look around", "kind": kind, "rawInput": raw}
    [event] = executor._handle_session_update({"sessionUpdate": "tool_call", **call})
    assert isinstance(event, ToolCallRequest)
    return event


@pytest.mark.parametrize(
    ("kind", "raw", "shown"),
    [
        ("execute", {"command": "ls"}, "bash"),
        ("execute", {"command": ["ls"]}, "Look around"),
        ("read", {"path": "a.txt"}, "read"),
        ("read", {"filePath": "a.txt"}, "read"),
        ("read", {}, "Look around"),
        ("edit", {"path": "a.txt", "old_str": "a", "new_str": "b"}, "edit"),
        ("edit", {"path": "a.txt", "file_text": "a"}, "write"),
        ("edit", "*** Begin Patch", "Look around"),
        ("search", {"path": "src", "pattern": "x"}, "Look around"),
    ],
)
def test_a_card_gets_the_name_of_what_the_call_does(kind: str, raw: Any, shown: str) -> None:
    event = _announce(_executor(), kind, raw)
    assert event.name == shown
    assert event.args == (raw if isinstance(raw, dict) else {})
    assert _announce(_executor("some-agent"), kind, raw).name == "Look around"


def test_policies_are_asked_about_the_call_as_the_agent_sent_it() -> None:
    raw = {"command": "git push"}
    asked, silent = _executor(), _executor()
    _announce(asked, "execute", raw)
    params = {"toolCall": {"toolCallId": "c1", "kind": "execute", "rawInput": raw}}
    # The same identity as for a request whose call was never shown.
    assert asked._extract_tool_call(params) == silent._extract_tool_call(params)
    assert asked._tool_names == {"c1": "Look around"}


def test_omnigents_own_tool_keeps_its_name() -> None:
    executor = _executor()
    executor._bridge_tool_aliases = frozenset({"Look around"})
    assert _announce(executor, "execute", {"command": "ls"}).name == "Look around"


@pytest.mark.parametrize(
    ("command", "result", "usage"),
    [
        (
            "copilot --acp",
            {"usage": {"inputTokens": 7}},
            {"input_tokens": 7, "context_tokens": 900, "model": None},
        ),
        ("copilot --acp", {}, {"context_tokens": 900, "model": None}),
        ("some-agent", {}, None),
    ],
)
def test_the_context_ring_gets_what_copilot_last_reported(
    command: str, result: dict[str, Any], usage: dict[str, Any] | None
) -> None:
    executor = _executor(command)
    for used in (100, 900):
        update = {"sessionUpdate": "usage_update", "used": used, "size": 64000}
        assert executor._handle_session_update(update) == []
    assert executor.max_context_tokens() == 64000
    assert executor._usage_with_active_model(result) == usage
    # A turn without a report of its own says nothing about the context.
    assert executor._usage_with_active_model({}) is None
