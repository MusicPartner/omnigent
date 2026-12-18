"""ACP agents ask the user through the ``ask_user_question`` relay tool and question card."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from omnigent._fork.codex_sdk_question import USER_QUESTION_TOOL_INSTRUCTION
from omnigent.harnesses.claude_native import bridge
from omnigent.inner import acp_question_tool
from omnigent.inner._acp_omnigent_mcp import OmnigentAcpMcp
from omnigent.inner.acp_executor import AcpAgentConfig, AcpExecutor
from omnigent.inner.executor import ToolCallRequest
from omnigent.runtime.harnesses._executor_adapter import (
    ExecutorAdapter,
    with_question_tool_instruction,
)
from omnigent.server.schemas import ElicitationResult

_QUESTION = {"question": "Which fix?", "options": [{"label": "A"}, {"label": "B"}]}
_ARGS = {"questions": [_QUESTION]}
_SERVER = {"name": "omnigent", "command": "python", "args": [], "env": []}


class _Turn:
    """The part of a turn context the question bridge uses: ``elicit`` and ``cancelled``."""

    def __init__(self, reply: ElicitationResult) -> None:
        self.reply = reply
        self.cancelled = asyncio.Event()
        self.seen: list[Any] = []

    async def elicit(self, elicitation_id: str, params: Any) -> ElicitationResult:
        self.seen.append(params)
        return self.reply


def _wired_executor(
    reply: ElicitationResult, policy_action: str | None = None
) -> tuple[AcpExecutor, _Turn]:
    """An ACP executor wired to a real adapter's question bridge, as on a turn."""
    executor = AcpExecutor(AcpAgentConfig(command="copilot --acp"))
    adapter = ExecutorAdapter(executor_factory=lambda: executor)
    turn = _Turn(reply)
    adapter._current_ctx = turn  # type: ignore[assignment]
    assert executor._ask_question_handler is None
    executor._ask_question_handler = adapter._stable_ask_question_handler
    if policy_action is not None:
        verdict = SimpleNamespace(action=policy_action, reason="no questions here")
        executor._policy_evaluator = AsyncMock(return_value=verdict)  # type: ignore[attr-defined]
    return executor, turn


def test_server_prefix_matches_the_relay() -> None:
    assert acp_question_tool._MCP_SERVER_NAME == bridge._MCP_SERVER_NAME


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("ask_user_question", True),
        ("omnigent-ask_user_question", True),
        ("mcp__omnigent__ask_user_question", True),
        ("gateway-ask_user_question", False),
        ("ask_user", False),
    ],
)
def test_question_tool_names(name: str, expected: bool) -> None:
    assert acp_question_tool.is_question_tool(name) is expected


@pytest.mark.asyncio
async def test_answers_come_back_from_the_question_card() -> None:
    executor, turn = _wired_executor(
        ElicitationResult(action="accept", content={"Which fix?": "B"}), "POLICY_ACTION_ALLOW"
    )

    result = await acp_question_tool.ask_user_question(executor, _ARGS)

    assert result == {"answers": {"Which fix?": "B"}}
    [params] = turn.seen
    assert params.ask_user_question["questions"][0]["question"] == "Which fix?"
    executor._policy_evaluator.assert_awaited_once_with(  # type: ignore[attr-defined]
        "PHASE_TOOL_CALL", {"name": "ask_user_question", "arguments": _ARGS}
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["decline", "cancel"])
async def test_a_dismissed_card_returns_a_reason_and_keeps_the_turn(action: str) -> None:
    # A timed-out card resolves as a cancel, so it takes this path too.
    executor, turn = _wired_executor(ElicitationResult(action=action))

    result = await acp_question_tool.ask_user_question(executor, _ARGS)

    assert result == {"result": "The user dismissed the question without answering."}
    assert not turn.cancelled.is_set()


@pytest.mark.asyncio
async def test_an_accept_without_answers_asks_for_plain_text() -> None:
    executor, _ = _wired_executor(ElicitationResult(action="accept", content={}))

    result = await acp_question_tool.ask_user_question(executor, _ARGS)

    assert "plain text" in result["result"]


@pytest.mark.asyncio
async def test_policy_deny_refuses_without_a_card() -> None:
    executor, turn = _wired_executor(ElicitationResult(action="accept"), "POLICY_ACTION_DENY")

    result = await acp_question_tool.ask_user_question(executor, _ARGS)

    assert result == {
        "error": "ask_user_question was blocked: no questions here",
        "blocked": True,
    }
    assert turn.seen == []


@pytest.mark.asyncio
async def test_policy_ask_shows_only_the_question_card() -> None:
    executor, turn = _wired_executor(
        ElicitationResult(action="accept", content={"Which fix?": "A"}), "POLICY_ACTION_ASK"
    )

    assert await acp_question_tool.ask_user_question(executor, _ARGS) == {
        "answers": {"Which fix?": "A"}
    }
    assert len(turn.seen) == 1


@pytest.mark.asyncio
async def test_without_a_question_bridge_the_tool_reports_an_error() -> None:
    executor = AcpExecutor(AcpAgentConfig(command="copilot --acp"))

    result = await acp_question_tool.ask_user_question(executor, _ARGS)

    assert "not available" in result["error"]


@pytest.mark.asyncio
async def test_other_tools_pass_through_to_the_dispatch_bridge() -> None:
    dispatch = AsyncMock(return_value={"result": "ok"})
    execute = acp_question_tool.with_question_tool(SimpleNamespace(), dispatch)

    assert await execute("sys_session_get_info", {"x": 1}, call_id="c1") == {"result": "ok"}
    dispatch.assert_awaited_once_with("sys_session_get_info", {"x": 1}, call_id="c1")


@pytest.mark.asyncio
@pytest.mark.parametrize("builtin_names", [[], ["sys_session_get_info"]])
async def test_relay_serves_the_tool_outside_dispatch_correlation(
    builtin_names: list[str], tmp_path: Path
) -> None:
    executor, _ = _wired_executor(ElicitationResult(action="accept", content={"Which fix?": "A"}))
    dispatch = AsyncMock(return_value={"result": "ok"})
    executor._tool_executor = dispatch  # type: ignore[attr-defined]
    builtin_tools = [{"name": name} for name in builtin_names]
    executor._omnigent_tools = builtin_tools
    captured: dict[str, Any] = {}

    def fake_servers(self: OmnigentAcpMcp, **kwargs: Any) -> list[dict[str, Any]]:
        captured.update(kwargs)
        return [_SERVER] if kwargs["tools"] else []

    with patch.object(OmnigentAcpMcp, "session_new_servers", fake_servers):
        assert executor._session_mcp_servers() == [_SERVER]

    with patch.object(bridge, "_read_relay_tool_specs", return_value=captured["tools"]):
        listed = bridge._handle_mcp_request("tools/list", None, tmp_path)["tools"]
    assert [tool["name"] for tool in listed] == [*builtin_names, "ask_user_question"]
    description = listed[-1]["description"]
    assert "open-ended" in description
    assert "instead of asking in chat" in description
    assert "type their own answer" in description
    assert executor._omnigent_tools is builtin_tools
    assert executor._tool_executor is dispatch  # type: ignore[attr-defined]
    assert executor._bridge_tool_aliases.issuperset(
        f"mcp__omnigent__{name}" for name in builtin_names
    )
    assert not any(acp_question_tool.is_question_tool(a) for a in executor._bridge_tool_aliases)
    relay_execute = captured["tool_executor"]
    assert await relay_execute("ask_user_question", _ARGS) == {"answers": {"Which fix?": "A"}}
    dispatch.assert_not_awaited()
    [event] = executor._handle_session_update(
        {"sessionUpdate": "tool_call", "toolCallId": "c1", "title": "ask_user_question"}
    )
    assert isinstance(event, ToolCallRequest)
    assert event.metadata["internally_executed"] is True


def test_relay_keeps_its_tools_without_a_question_bridge() -> None:
    executor = AcpExecutor(AcpAgentConfig(command="copilot --acp"))
    executor._tool_executor = AsyncMock()  # type: ignore[attr-defined]
    executor._omnigent_tools = [{"name": "sys_session_get_info"}]
    captured: dict[str, Any] = {}

    def fake_servers(self: OmnigentAcpMcp, **kwargs: Any) -> list[dict[str, Any]]:
        captured.update(kwargs)
        return [_SERVER]

    with patch.object(OmnigentAcpMcp, "session_new_servers", fake_servers):
        executor._session_mcp_servers()

    assert captured["tools"] == [{"name": "sys_session_get_info"}]


def _permission(title: str) -> dict[str, Any]:
    return {
        "toolCall": {"toolCallId": "c1", "title": title, "kind": "other", "rawInput": _ARGS},
        "options": [
            {"optionId": "allow", "name": "Allow", "kind": "allow_once"},
            {"optionId": "reject", "name": "Reject", "kind": "reject_once"},
        ],
    }


@pytest.mark.asyncio
async def test_question_permission_is_allowed_without_an_approval_card() -> None:
    executor = AcpExecutor(AcpAgentConfig(command="copilot --acp"))
    executor._elicitation_choice_handler = AsyncMock(return_value="Allow")
    executor._elicitation_handler = AsyncMock(return_value=True)

    assert await executor._decide_permission(_permission("omnigent-ask_user_question")) == (
        True,
        None,
    )
    executor._elicitation_choice_handler.assert_not_awaited()
    executor._elicitation_handler.assert_not_awaited()


@pytest.mark.asyncio
async def test_question_permission_still_obeys_a_policy_deny() -> None:
    executor = AcpExecutor(AcpAgentConfig(command="copilot --acp"))
    executor._elicitation_handler = AsyncMock(return_value=True)
    verdict = SimpleNamespace(action="POLICY_ACTION_DENY")
    executor._policy_evaluator = AsyncMock(return_value=verdict)  # type: ignore[attr-defined]

    assert await executor._decide_permission(_permission("omnigent-ask_user_question")) == (
        False,
        None,
    )


@pytest.mark.asyncio
async def test_other_permissions_still_get_their_card() -> None:
    executor = AcpExecutor(AcpAgentConfig(command="copilot --acp"))
    executor._elicitation_choice_handler = AsyncMock(return_value="Reject")

    assert await executor._decide_permission(_permission("gateway-ask_user_question")) == (
        False,
        "reject",
    )
    executor._elicitation_choice_handler.assert_awaited_once()


@pytest.mark.parametrize(("relay_on", "instructed"), [(True, True), (False, False)])
def test_instruction_follows_the_relay(relay_on: bool, instructed: bool) -> None:
    executor = AcpExecutor(AcpAgentConfig(command="copilot --acp", omnigent_mcp=relay_on))

    prompt = with_question_tool_instruction(executor, "Be brief.")

    assert (USER_QUESTION_TOOL_INSTRUCTION in prompt) is instructed
    assert "ask_user_question" in USER_QUESTION_TOOL_INSTRUCTION
