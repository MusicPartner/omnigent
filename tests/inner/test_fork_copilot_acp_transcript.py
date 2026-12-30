"""What the chat shows of an ACP agent's tool calls and context, over the executor's own reader."""

from __future__ import annotations

import os
from typing import Any
from unittest.mock import Mock

import pytest

from omnigent._fork.copilot_session_report import SessionReport, warning_text
from omnigent.inner.acp_executor import AcpAgentConfig, AcpExecutor
from omnigent.inner.executor import TextChunk, ToolCallRequest
from omnigent.inner.native_attachments import framework_text_notice_block


def _executor(command: str = "copilot --acp") -> AcpExecutor:
    return AcpExecutor(AcpAgentConfig(command=command))


def _announce(executor: AcpExecutor, kind: str, raw: object) -> ToolCallRequest:
    call = {"toolCallId": "c1", "title": "Look around", "kind": kind, "rawInput": raw}
    [event] = executor._handle_session_update({"sessionUpdate": "tool_call", **call})
    assert isinstance(event, ToolCallRequest)
    return event


# The name of the CLI's own shell, which its record of the call has.
_SHELL = "powershell" if os.name == "nt" else "bash"


@pytest.mark.parametrize(
    ("kind", "raw", "shown"),
    [
        ("execute", {"command": "ls"}, _SHELL),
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
            {"input_tokens": 7, "context_tokens": 900, "context_window": 64000, "model": None},
        ),
        ("copilot --acp", {}, {"context_tokens": 900, "context_window": 64000, "model": None}),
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


@pytest.mark.parametrize(
    ("command", "total", "billed"),
    [
        ("copilot --acp", {"totalTokens": 1050}, 100),
        ("copilot --acp", {}, 100),
        # The total has the cached ones on top, so the input never held them.
        ("copilot --acp", {"totalTokens": 1950}, 1000),
        ("some-agent", {"totalTokens": 1050}, 1000),
    ],
)
def test_copilots_cached_tokens_are_not_billed_as_new_input_too(
    command: str, total: dict[str, int], billed: int
) -> None:
    counts = {"inputTokens": 1000, "outputTokens": 50, "cachedReadTokens": 900, **total}
    usage = _executor(command)._usage_with_active_model({"usage": counts})
    assert usage is not None
    assert (usage["input_tokens"], usage["cache_read_input_tokens"]) == (billed, 900)
    assert usage.get("total_tokens") == total.get("totalTokens")


def _reported(sent: int, out: int, read: int, written: int, *, apart: int = 0) -> dict[str, Any]:
    counts = {"inputTokens": sent, "outputTokens": out, "totalTokens": sent + out + apart}
    return {"usage": {**counts, "cachedReadTokens": read, "cachedWriteTokens": written}}


def _counted(executor: AcpExecutor, result: dict[str, Any]) -> tuple[int, ...]:
    usage = executor._usage_with_active_model(result)
    assert usage is not None
    cached = usage["cache_read_input_tokens"], usage["cache_creation_input_tokens"]
    return (usage["input_tokens"], usage["output_tokens"], *cached)


def test_each_token_of_a_copilot_session_is_counted_in_one_turn_and_once() -> None:
    executor = _executor()
    executor._session_id = "first"
    # As Copilot 1.0.129 sent them; the model reported 60, 51 and 11 + 13 new tokens.
    turns = [(32060, 7, 0, 32000), (64439, 15, 32328, 32000), (130163, 29, 96828, 33200)]
    counted = [_counted(executor, _reported(*turn)) for turn in turns]
    assert counted == [(60, 7, 0, 32000), (51, 8, 32328, 0), (24, 14, 64500, 1200)]
    # A command such as /compact repeats the total.
    assert _counted(executor, _reported(*turns[-1])) == (0, 0, 0, 0)
    # A report without the cached counts does not start them again at zero.
    without = {"inputTokens": 131163, "outputTokens": 30, "totalTokens": 131193}
    usage = executor._usage_with_active_model({"usage": without})
    assert usage == {"input_tokens": 1000, "output_tokens": 1, "total_tokens": 1001}
    assert _counted(executor, _reported(164163, 40, 128828, 33200)) == (1000, 10, 32000, 0)
    # The total of another session starts at zero, also when it is the larger one.
    executor._session_id = "second"
    assert _counted(executor, _reported(140000, 40, 100000, 34000)) == (6000, 40, 100000, 34000)
    # The same session loaded by a new process starts at zero too.
    executor._proc = Mock(returncode=None)
    assert _counted(executor, _reported(150000, 50, 110000, 35000)) == (5000, 50, 110000, 35000)


def test_a_copilot_that_reports_each_turn_or_cached_tokens_apart_is_counted_once_too() -> None:
    executor = _executor()
    assert _counted(executor, _reported(32060, 7, 0, 32000)) == (60, 7, 0, 32000)
    assert _counted(executor, _reported(32379, 8, 32328, 0)) == (51, 8, 32328, 0)
    apart = _reported(60, 7, 900, 100, apart=1000)
    assert _counted(_executor(), apart) == (60, 7, 900, 100)


def test_the_counts_of_another_agent_stay_as_it_sent_them() -> None:
    executor = _executor("some-agent")
    for _ in range(2):
        assert _counted(executor, _reported(1000, 50, 900, 10)) == (1000, 50, 900, 10)


_WARNS = "Warning: Connected Connectors could not be loaded; existing tools stay available."


def _chunk(text: str, **fields: Any) -> dict[str, Any]:
    content = {"type": "text", "text": text}
    return {"sessionUpdate": "agent_message_chunk", "content": content, **fields}


@pytest.mark.parametrize(
    ("command", "update", "shown"),
    [
        ("copilot --acp", _chunk(_WARNS), SessionReport(notice=warning_text(_WARNS[9:]))),
        ("copilot --acp", _chunk("OK", messageId="m1"), TextChunk(text="OK")),
        # The model may begin its reply with the same word.
        ("copilot --acp", _chunk(_WARNS, messageId="m1"), TextChunk(text=_WARNS)),
        # The answer of a command has no message id either.
        ("copilot --acp", _chunk("Context: 12%"), TextChunk(text="Context: 12%")),
        ("copilot --acp", _chunk("Info: up to date"), TextChunk(text="Info: up to date")),
        ("some-agent", _chunk(_WARNS), TextChunk(text=_WARNS)),
    ],
)
def test_only_a_warning_of_copilot_itself_is_a_notice_and_no_reply(
    command: str, update: dict[str, Any], shown: Any
) -> None:
    assert _executor(command)._handle_session_update(update) == [shown]


@pytest.mark.parametrize(
    ("text", "told"), [("ship it", True), ("/compact", False)], ids=["message", "command"]
)
async def test_notices_go_to_the_agent_beside_the_message_and_never_with_a_command(
    text: str, told: bool
) -> None:
    executor = AcpExecutor(AcpAgentConfig(command="unused", omnigent_mcp=False))
    executor._proc = Mock(returncode=None)
    executor._initialized = True
    executor._session_id = "acp-session"
    executor._system_prompt_sent = True
    prompts: list[Any] = []

    async def send(message: dict[str, Any]) -> None:
        prompts.append(message["params"]["prompt"])
        executor._pending[message["id"]].set_result({"result": {"stopReason": "end_turn"}})

    executor._send = send  # type: ignore[method-assign]
    content = [framework_text_notice_block("The host restarted."), _input(text)]
    messages: Any = [{"role": "user", "content": content}]
    async for _ in executor.run_turn(messages, [], "system"):
        pass
    [prompt] = prompts
    notice = [{"type": "text", "text": "The host restarted."}] if told else []
    assert [block for block in prompt if block["text"] == "The host restarted."] == notice
    assert any(block["text"] == text for block in prompt)


def _input(text: str) -> dict[str, Any]:
    return {"type": "input_text", "text": text}
