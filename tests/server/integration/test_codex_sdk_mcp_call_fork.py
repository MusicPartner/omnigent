"""A call of an agent's MCP server from Codex without a terminal: one card, one count.

The hook's gate, the runner's two proxies and the server are real; Codex and the runner that would
execute the tool are fakes.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
import pytest_asyncio

from omnigent._fork import patches
from omnigent.inner.codex_executor import CodexExecutor
from omnigent.inner.codex_sdk_policy_hook import CodexPolicyGate
from omnigent.inner.executor import TurnComplete
from omnigent.runner import pending_approvals
from omnigent.runner.identity import RUNNER_TUNNEL_TOKEN_HEADER, token_bound_runner_id
from omnigent.runner.proxy_mcp_manager import ProxyMcpManager
from omnigent.runtime import get_caps, get_conversation_store, session_stream
from omnigent.runtime.caps import RuntimeCaps
from omnigent.server.routes._sessions import orchestration
from omnigent.spec.types import FunctionPolicySpec, FunctionRef
from tests.inner.test_codex_executor import _FakeAppSession
from tests.server.helpers import (
    create_session_for_agent,
    create_test_agent,
    policy_tool_call_request,
)

patches.install()

_TOKEN = "token-of-the-bound-runner"
_TOOL = "echo__say"
_ARGUMENTS = {"text": "hello"}


def ask_about_every_call(event: dict[str, Any]) -> dict[str, Any]:
    return {"result": "ASK" if event.get("type") == "tool_call" else "ALLOW", "reason": "sure?"}


class _Session:
    """One session with Codex's gate, a person who approves every card, and a runner."""

    def __init__(self, client: httpx.AsyncClient, session_id: str) -> None:
        self._client = client
        self._url = f"/v1/sessions/{session_id}"
        self._id = session_id
        self._proxy = ProxyMcpManager(session_id=session_id, ap_client=client)
        self._gate: CodexPolicyGate | None = None
        self.cards: list[str] = []
        self.executed: list[object] = []

    async def _evaluate(self, _phase: str, data: dict[str, Any]) -> SimpleNamespace:
        request = policy_tool_call_request(data["name"], data["arguments"])
        answer = (await self._client.post(f"{self._url}/policies/evaluate", json=request)).json()
        return SimpleNamespace(action=answer["result"], reason=answer.get("reason"))

    async def start_turn(self) -> None:
        executor = CodexExecutor(
            codex_path="codex",
            app_session_factory=lambda **_: _FakeAppSession([[TurnComplete(response="")]]),
        )
        executor._policy_evaluator = self._evaluate  # type: ignore[attr-defined]
        tools: list[Any] = [{"type": "function", "name": _TOOL, "parameters": {}}]
        message: Any = {"role": "user", "content": "hi", "session_id": self._id}
        _ = [event async for event in executor.run_turn([message], tools, "")]
        self._gate = CodexPolicyGate(executor)

    async def approve_every_card(self) -> None:
        async for event in session_stream.subscribe(self._id):
            if event.get("type") != "response.elicitation_request":
                continue
            card = event["elicitation_id"]
            self.cards.append(card)
            await self._client.post(
                f"{self._url}/elicitations/{card}/resolve", json={"action": "accept"}
            )
            # A card of the ``/mcp`` route waits in the runner; one of the hook does not.
            for _ in range(100):
                if pending_approvals.resolve(card, True):
                    break
                await asyncio.sleep(0.01)

    async def through_the_hook(self) -> str:
        """Codex asks its hook, then calls the tool unless the hook objects."""
        assert self._gate is not None
        refusal = await self._gate.decide({"tool_name": _TOOL, "tool_input": _ARGUMENTS})
        return json.dumps(refusal) if refusal else await self.without_the_hook()

    async def without_the_hook(self) -> str:
        return await self._proxy.call_tool(None, _TOOL, _ARGUMENTS)


_Start = Callable[[FunctionRef], Awaitable[_Session]]


@pytest_asyncio.fixture
async def start(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[_Start]:
    people: list[asyncio.Task[None]] = []
    runners: list[httpx.AsyncClient] = []

    async def start_session(function: FunctionRef) -> _Session:
        rule = FunctionPolicySpec(name="admin__rule", on=None, function=function)
        caps = RuntimeCaps(execution_timeout=get_caps().execution_timeout, default_policies=[rule])
        monkeypatch.setattr("omnigent.server.routes.sessions.get_caps", lambda: caps)
        agent = await create_test_agent(client)
        session_id = await create_session_for_agent(client, agent["id"])
        await asyncio.to_thread(
            get_conversation_store().set_runner_id, session_id, token_bound_runner_id(_TOKEN)
        )
        client.headers[RUNNER_TUNNEL_TOKEN_HEADER] = _TOKEN
        session = _Session(client, session_id)

        def execute(request: httpx.Request) -> httpx.Response:
            session.executed.append(json.loads(request.content)["params"]["arguments"])
            return httpx.Response(200, json={"result": {"output": "ran"}})

        runners.append(
            httpx.AsyncClient(transport=httpx.MockTransport(execute), base_url="http://runner")
        )
        monkeypatch.setattr(
            orchestration, "_get_runner_client", AsyncMock(return_value=runners[-1])
        )
        await session.start_turn()
        people.append(asyncio.create_task(session.approve_every_card()))
        await asyncio.sleep(0)
        return session

    yield start_session
    for person in people:
        person.cancel()
    for runner in runners:
        await runner.aclose()


async def test_each_call_gets_its_own_card_and_only_one(start: _Start) -> None:
    session = await start(FunctionRef(f"{__name__}.ask_about_every_call"))

    assert "ran" in await session.through_the_hook()
    assert len(session.cards) == 1
    # The same call again is another call, also when Codex ran no hook for it.
    assert "ran" in await session.through_the_hook()
    assert "ran" in await session.without_the_hook()
    assert len(session.cards) == 3
    assert session.executed == [_ARGUMENTS] * 3


async def test_a_counting_policy_counts_a_call_once(start: _Start) -> None:
    limit = "omnigent.policies.builtins.safety.max_tool_calls_per_session"
    session = await start(FunctionRef(limit, {"limit": 2}))

    assert "ran" in await session.through_the_hook()
    assert "ran" in await session.through_the_hook()
    assert "Exceeded 2 tool calls" in await session.through_the_hook()
    assert session.executed == [_ARGUMENTS] * 2
