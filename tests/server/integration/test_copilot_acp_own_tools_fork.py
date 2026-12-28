"""Omnigent's own tools on Copilot ACP: which step applies a policy that names them.

The gate of the CLI's hook, the runner's proxy and the server are real; the runner that would
execute the tool is a fake.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest

from omnigent._fork import patches
from omnigent.inner import copilot_own_tools
from omnigent.inner.acp_assisted import AssistedGate
from omnigent.inner.acp_executor import AcpAgentConfig, AcpExecutor
from omnigent.policies.function import resolve_function_policy
from omnigent.policies.types import EvaluationContext
from omnigent.runner import pending_approvals
from omnigent.runner.identity import RUNNER_TUNNEL_TOKEN_HEADER, token_bound_runner_id
from omnigent.runner.proxy_mcp_manager import ProxyMcpManager
from omnigent.runtime import get_caps, get_conversation_store, session_stream
from omnigent.runtime.caps import RuntimeCaps
from omnigent.server.routes._sessions import orchestration
from omnigent.spec.types import FunctionPolicySpec, FunctionRef, Phase
from tests.server.helpers import create_session_for_agent, create_test_agent

patches.install()

_BUILTINS = "omnigent.policies.builtins"
_TOKEN = "token-of-the-bound-runner"


def deny_os_tools(event: dict[str, Any]) -> dict[str, Any]:
    """A person's own rule on ``sys_os_*``."""
    data = event.get("data")
    name = data.get("name") if isinstance(data, dict) else None
    ours = event.get("type") == "tool_call" and str(name).startswith("sys_os_")
    return {"result": "DENY", "reason": "no os tools"} if ours else {"result": "ALLOW"}


_WRITE = ("sys_os_write", {"path": "a.txt", "content": "x"})
_POLICIES = [
    pytest.param(
        FunctionRef(f"{_BUILTINS}.safety.ask_on_os_tools"), *_WRITE, "ASK", id="ask_on_os_tools"
    ),
    pytest.param(FunctionRef(f"{__name__}.deny_os_tools"), *_WRITE, "DENY", id="deny-rule"),
    pytest.param(
        FunctionRef(f"{_BUILTINS}.orchestration.read_only_os", {}), *_WRITE, "DENY", id="read_only"
    ),
    pytest.param(
        FunctionRef(f"{_BUILTINS}.orchestration.blast_radius", {}),
        "sys_os_shell",
        {"command": "git push --force origin main"},
        "DENY",
        id="blast_radius-deny",
    ),
    pytest.param(
        FunctionRef(f"{_BUILTINS}.orchestration.blast_radius", {}),
        "sys_os_shell",
        {"command": "git push origin topic"},
        "ASK",
        id="blast_radius-ask",
    ),
]


@pytest.mark.parametrize("bare", [True, False], ids=["bare-name", "full-name"])
@pytest.mark.parametrize(("function", "tool", "arguments", "verdict"), _POLICIES)
async def test_a_policy_on_our_tools_holds_where_the_tool_runs(
    client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    function: FunctionRef,
    tool: str,
    arguments: dict[str, Any],
    verdict: str,
    bare: bool,
) -> None:
    """The hook misses the policy under Copilot's full name; the server never does."""
    spec = FunctionPolicySpec(name="admin__rule", on=None, function=function)
    caps = RuntimeCaps(execution_timeout=get_caps().execution_timeout, default_policies=[spec])
    monkeypatch.setattr("omnigent.server.routes.sessions.get_caps", lambda: caps)
    policy = resolve_function_policy(spec)
    agent = await create_test_agent(client)
    session_id = await create_session_for_agent(client, agent["id"])
    await asyncio.to_thread(
        get_conversation_store().set_runner_id, session_id, token_bound_runner_id(_TOKEN)
    )
    client.headers[RUNNER_TUNNEL_TOKEN_HEADER] = _TOKEN
    executed: list[object] = []

    def execute(request: httpx.Request) -> httpx.Response:
        executed.append(json.loads(request.content))
        return httpx.Response(200, json={"result": {"output": "ok"}})

    runner = httpx.AsyncClient(transport=httpx.MockTransport(execute), base_url="http://runner")
    monkeypatch.setattr(orchestration, "_get_runner_client", AsyncMock(return_value=runner))
    cards: list[str] = []

    async def decline() -> None:
        async for event in session_stream.subscribe(session_id):
            if event.get("type") == "response.elicitation_request":
                cards.append(event["elicitation_id"])
                while not pending_approvals.resolve(cards[-1], False):
                    await asyncio.sleep(0.01)

    async def evaluate(_phase: str, data: dict[str, Any]) -> SimpleNamespace:
        call = EvaluationContext(phase=Phase.TOOL_CALL, content=data, tool_name=data["name"])
        result = await policy.evaluate(call, {})
        return SimpleNamespace(action=f"POLICY_ACTION_{result.action.name}", reason="by the hook")

    executor = AcpExecutor(
        AcpAgentConfig(command="copilot --acp", permission_mode="allow-all"), cwd=str(tmp_path)
    )
    executor._policy_evaluator = evaluate
    executor._elicitation_handler = hook_card = AsyncMock(return_value=True)
    executor._mcp._relay = SimpleNamespace(_advertised_tool_names=frozenset({tool}))
    # With a namesake of our server the gate judges the call by its full name.
    servers = [] if bare else ["omnigent"]
    copilot_own_tools.note_spawn_env(executor, {})
    copilot_own_tools.look_for_namesakes(executor, lambda *_args: servers)

    answer: Any = await AssistedGate(executor).decide(
        {"toolName": f"omnigent-{tool}", "toolArgs": json.dumps(arguments)}
    )
    person = asyncio.create_task(decline())
    try:
        output = await ProxyMcpManager(session_id=session_id, ap_client=client).call_tool(
            None, tool, arguments
        )
    finally:
        person.cancel()
        await runner.aclose()

    assert (answer is not None) is (bare and verdict == "DENY")
    hook_card.assert_not_awaited()
    # Whatever the hook said, the tool did not run, and a person was asked at most once.
    assert executed == []
    assert "error" in output.lower()
    assert len(cards) == (verdict == "ASK")
