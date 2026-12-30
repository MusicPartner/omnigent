"""A Copilot CLI (ACP) turn fails when the CLI reports an error event, never for its words.

Covers ``omnigent._fork.copilot_acp_errors`` through the executor's own stdout reader.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest

from omnigent._fork.copilot_acp_live_mcp import MCP_EVENTS
from omnigent.inner.acp_executor import AcpAgentConfig, AcpExecutor
from omnigent.inner.executor import ExecutorError, ExecutorEvent, TextChunk, TurnComplete

_REASON = "429 Rate limit reached for this key."
_EVENT = "github.com/copilot/sessionEvent"


def _error(method: str = _EVENT, **fields: object) -> dict[str, Any]:
    data = {"errorType": "rate_limit", "message": _REASON, "statusCode": 429}
    params = {"sessionId": "s", "type": "session.error", "data": data, **fields}
    return {"method": method, "params": params}


class _Agent:
    """Answers the executor's requests on its stdout; a prompt first sends ``events``."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, command: str) -> None:
        self.executor = AcpExecutor(AcpAgentConfig(command=command, omnigent_mcp=False))
        self.stdout = asyncio.StreamReader()
        self.initialize: dict[str, Any] = {}
        self.events: list[dict[str, Any]] = []
        process = SimpleNamespace(returncode=None, stdout=self.stdout)
        monkeypatch.setattr(self.executor, "_proc", process)
        monkeypatch.setattr(self.executor, "_send", self._answer)

    def _say(self, **message: object) -> None:
        self.stdout.feed_data(json.dumps({"jsonrpc": "2.0", **message}).encode() + b"\n")

    async def _answer(self, request: dict[str, Any]) -> None:
        result: dict[str, object] = {"sessionId": "s"}
        if request["method"] == "initialize":
            self.initialize = request["params"]
        elif request["method"] == "session/prompt":
            for event in self.events:
                self._say(**event)
            # What the CLI sends for a failed model call: reply text and a normal end.
            content = {"type": "text", "text": f"Error: {_REASON}"}
            update = {"sessionUpdate": "agent_message_chunk", "content": content}
            self._say(method="session/update", params={"sessionId": "s", "update": update})
            result = {"stopReason": "end_turn"}
        self._say(id=request["id"], result=result)

    async def turn(self, *events: dict[str, Any]) -> list[ExecutorEvent]:
        self.events = list(events)
        reader = asyncio.create_task(self.executor._read_stdout())
        try:
            messages = [{"role": "user", "content": "Hi"}]
            return [event async for event in self.executor.run_turn(messages, [], "")]
        finally:
            reader.cancel()


@pytest.mark.parametrize(
    ("command", "events", "fails"),
    [
        ("copilot --acp", [_error()], True),
        # ACP libraries put an underscore before the name of a vendor's notification.
        ("copilot --acp", [_error(f"_{_EVENT}")], True),
        ("copilot --acp", [_error(agentId="sub-agent")], False),
        ("copilot --acp", [_error(type="session.info")], False),
        ("copilot --acp", [], False),
        ("example --acp", [_error()], False),
    ],
)
async def test_only_an_error_event_of_copilots_main_agent_fails_the_turn(
    monkeypatch: pytest.MonkeyPatch, command: str, events: list[dict[str, Any]], fails: bool
) -> None:
    agent = _Agent(monkeypatch, command)

    turn = await agent.turn(*events)

    assert [event.text for event in turn if isinstance(event, TextChunk)] == [f"Error: {_REASON}"]
    if fails:
        assert not any(isinstance(event, TurnComplete) for event in turn)
        assert turn[-1] == ExecutorError(message=_REASON, retryable=True, preserve_session=True)
    else:
        assert isinstance(turn[-1], TurnComplete)
    # The failure belongs to its own turn.
    assert isinstance((await agent.turn())[-1], TurnComplete)


@pytest.mark.parametrize(
    ("command", "meta"),
    [
        ("copilot --acp", {"github.com/copilot": {"events": ["session.error", *MCP_EVENTS]}}),
        ("example --acp", None),
    ],
)
async def test_only_copilot_is_asked_for_its_own_events(
    monkeypatch: pytest.MonkeyPatch, command: str, meta: object
) -> None:
    agent = _Agent(monkeypatch, command)

    await agent.turn()

    capabilities = agent.initialize["clientCapabilities"]
    assert capabilities.get("_meta") == meta
    assert capabilities["terminal"] is False
