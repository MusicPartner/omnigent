"""An open question ends with the harness that asked it, so the next message is not held back.

The harness that asked can die while its approval card is open: Codex is ended when a program ends
its tool check, and any command line tool can crash. Nobody can use the answer then.
"""

from __future__ import annotations

import asyncio
import json
import shlex
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from omnigent.inner.acp_executor import AcpAgentConfig, AcpExecutor
from omnigent.inner.executor import ExecutorError, MockExecutor
from omnigent.runner import create_runner_app
from omnigent.runtime.harnesses import process_manager
from omnigent.runtime.harnesses._executor_adapter import ExecutorAdapter
from omnigent.runtime.harnesses._scaffold import TurnContext
from omnigent.server.schemas import CreateResponseRequest
from omnigent.spec.types import AgentSpec
from tests.runner.conftest import _FakeProcessManager, _sse
from tests.runner.helpers import NullServerClient
from tests.runner.test_stream_failure_diagnostics import _CONV_ID, _streamed_events

_CHECK = {
    "type": "policy_evaluation.requested",
    "evaluation_id": "poleval_1",
    "phase": "PHASE_TOOL_CALL",
    "data": {"name": "Bash", "arguments": {"command": "ls"}},
}


class _Server(NullServerClient):
    """A server whose policy asks a person, who answers when *answer* is set."""

    def __init__(self) -> None:
        self.asked = asyncio.Event()
        self.answer = asyncio.Event()
        self.closed = False

    async def post(self, url: str, **kwargs: Any) -> Any:
        if not url.endswith("/policies/evaluate"):
            return await super().post(url, **kwargs)
        self.asked.set()
        try:
            await self.answer.wait()
        except asyncio.CancelledError:
            self.closed = True
            raise
        return httpx.Response(200, json={"result": "POLICY_ACTION_ALLOW"})


class _Harness(httpx.AsyncByteStream):
    """The event stream of a harness whose first turn asks and whose later ones only complete."""

    def __init__(self, server: _Server, end: str) -> None:
        self.server = server
        self.end = end
        self.verdicts: list[str] = []
        self.answered = asyncio.Event()
        self.turns = 0

    async def handle(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(await request.aread())
        if body["type"] == "policy_verdict":
            if self.end == "answered late":
                raise httpx.ConnectError("the harness is gone")
            self.verdicts.append(body["action"])
            self.answered.set()
            return httpx.Response(204)
        return httpx.Response(200, stream=self)

    async def __aiter__(self) -> AsyncIterator[bytes]:
        self.turns += 1
        response = {"id": f"resp_{self.turns}", "model": "plain-agent", "created_at": 1}

        def event(kind: str, status: str, **more: Any) -> bytes:
            frame = {"type": kind, "response": {**response, "status": status, **more}}
            return _sse(frame).encode()

        yield event("response.created", "in_progress")
        if self.turns == 1:
            yield _sse(_CHECK).encode()
            await self.server.asked.wait()
            if self.end == "answered":
                self.server.answer.set()
                await self.answered.wait()
            elif self.end != "broken":
                if self.end == "answered late":
                    asyncio.get_running_loop().call_later(0.5, self.server.answer.set)
                error = {"code": "harness_error", "message": "Codex was stopped"}
                yield event("response.failed", "failed", error=error)
                return
            else:
                raise httpx.ReadError("the harness is gone")
        yield event("response.completed", "completed")


@pytest.mark.parametrize("end", ["failed", "broken", "answered", "answered late"])
async def test_a_message_after_the_end_of_the_harness_starts_a_turn(
    end: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "omnigent.runtime.workflow._build_openai_agents_sdk_spawn_env", lambda _spec: {}
    )
    server = _Server()
    harness = _Harness(server, end)

    async def spec(_agent_id: str, _session_id: str | None = None) -> AgentSpec:
        return AgentSpec(spec_version=1, name="plain-agent")

    async with process_manager._HarnessHttpClient(
        transport=httpx.MockTransport(harness.handle), base_url="http://harness"
    ) as client:
        app = create_runner_app(
            process_manager=_FakeProcessManager(client),  # type: ignore[arg-type]
            spec_resolver=spec,
            server_client=server,  # type: ignore[arg-type]
        )
        async with asyncio.timeout(20):
            first = [event["type"] for event in await _streamed_events(app, _CONV_ID)]
            # A broken stream leaves the check behind; nothing waits for it.
            while not server.closed and not server.answer.is_set():
                await asyncio.sleep(0.05)
            second = [event["type"] for event in await _streamed_events(app, _CONV_ID)]

    assert ("response.completed" if end == "answered" else "response.failed") in first
    assert "response.completed" in second
    assert harness.turns == 2
    assert harness.verdicts == (["POLICY_ACTION_ALLOW"] if end == "answered" else [])


async def test_the_open_questions_of_a_failed_turn_are_closed() -> None:
    """Their answers cannot reach the harness any more, so the card must go before the turn."""
    executor = MockExecutor()
    asked: list[asyncio.Task[Any]] = []

    async def run_turn(*_args: Any, **_kwargs: Any) -> AsyncIterator[ExecutorError]:
        call = ("Bash", {"command": "ls"})
        asked.append(asyncio.ensure_future(executor._elicitation_handler(*call)))
        asked.append(
            asyncio.ensure_future(executor._policy_evaluator("PHASE_TOOL_CALL", {"name": "Bash"}))
        )
        await asyncio.sleep(0)
        yield ExecutorError(message="the harness is gone")

    executor.run_turn = run_turn  # type: ignore[method-assign]
    ctx = TurnContext("resp", asyncio.Queue(), asyncio.Event())

    with pytest.raises(RuntimeError, match="the harness is gone"):
        await ExecutorAdapter(executor_factory=lambda: executor).run_turn(
            CreateResponseRequest(model="agent", input="hi"), ctx
        )

    events = [ctx._event_queue.get_nowait() for _ in range(ctx._event_queue.qsize())]
    resolved = [event for event in events if event.type == "response.elicitation_resolved"]
    done, waiting = await asyncio.wait(asked, timeout=0.1)
    for task in waiting:
        task.cancel()
    assert [event.reason for event in resolved] == ["unanswered"]
    assert len(done) == 2


_AGENT = """
import json, sys

def send(**message):
    print(json.dumps({"jsonrpc": "2.0", **message}), flush=True)

for line in sys.stdin:
    message = json.loads(line)
    method = message.get("method")
    if method == "initialize":
        send(id=message["id"], result={"protocolVersion": 1, "agentCapabilities": {}})
    elif method == "session/new":
        send(id=message["id"], result={"sessionId": "s1"})
    elif method == "session/prompt":
        call = {"toolCallId": "c1", "kind": "execute", "rawInput": {"command": "ls"}}
        options = [{"optionId": "one", "name": "Allow", "kind": "allow_once"}]
        params = {"sessionId": "s1", "toolCall": call, "options": options}
        send(id=99, method="session/request_permission", params=params)
"""


async def test_an_acp_turn_ends_with_an_agent_that_died_while_it_asked(tmp_path: Path) -> None:
    agent = tmp_path / "agent.py"
    agent.write_text(_AGENT, encoding="utf-8")
    command = shlex.join([sys.executable, str(agent)])
    executor = AcpExecutor(AcpAgentConfig(command=command), cwd=str(tmp_path))
    closed = asyncio.Event()

    async def ask(*_call: Any) -> bool:
        assert executor._proc is not None
        executor._proc.kill()
        try:
            await asyncio.Event().wait()
        finally:
            closed.set()
        return True

    executor._elicitation_handler = ask  # type: ignore[attr-defined]
    try:
        async with asyncio.timeout(20):
            messages = [{"role": "user", "content": "hi"}]
            events = [event async for event in executor.run_turn(messages, [], "")]
    finally:
        await executor.close()

    assert closed.is_set()
    assert isinstance(events[-1], ExecutorError)
