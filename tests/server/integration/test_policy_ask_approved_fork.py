"""Native Copilot's calls get one verdict and one question: what the server adds for that."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest

from omnigent._fork.copilot_native_hooks import (
    call_digest,
    checked_call,
    hook_headers,
    hook_url,
)
from omnigent._wrapper_labels import COPILOT_NATIVE_WRAPPER_VALUE, WRAPPER_LABEL_KEY
from omnigent.harnesses.claude_native.bridge import start_tool_relay
from omnigent.harnesses.copilot_native import bridge
from omnigent.runner import pending_approvals
from omnigent.runner.identity import RUNNER_TUNNEL_TOKEN_HEADER, token_bound_runner_id
from omnigent.runner.policy_proxy import _evaluate_policy_via_omnigent
from omnigent.runner.proxy_mcp_manager import ProxyMcpManager
from omnigent.runtime import get_conversation_store, session_stream
from omnigent.runtime.harnesses._scaffold import PolicyVerdictEvent
from omnigent.runtime.tool_events import APPROVAL_MARK, PolicyCard
from omnigent.server.routes._sessions import orchestration
from tests.server.helpers import create_session_for_agent, create_test_agent
from tests.server.helpers import policy_tool_call_request as tool_call
from tests.server.integration import test_sessions_policy_evaluate as evaluate_tests


@pytest.mark.parametrize(
    ("action", "expected"),
    [
        ("accept", {"result": "POLICY_ACTION_ALLOW", "approved": True}),
        (
            "decline",
            {"result": "POLICY_ACTION_DENY", "reason": "admin__ask_bash: Approve running Bash?"},
        ),
    ],
)
async def test_only_an_approved_card_is_marked(
    client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    action: str,
    expected: dict[str, object],
) -> None:
    evaluate_tests._patch_default_policies(monkeypatch, f"{evaluate_tests.__name__}._ask_for_bash")
    agent = await create_test_agent(client)
    session_id = await create_session_for_agent(client, agent["id"])
    await asyncio.to_thread(
        get_conversation_store().set_labels,
        session_id,
        {WRAPPER_LABEL_KEY: COPILOT_NATIVE_WRAPPER_VALUE},
    )
    url = f"/v1/sessions/{session_id}"

    allowed = await client.post(f"{url}/policies/evaluate", json=tool_call("Read"))
    assert allowed.json() == {"result": "POLICY_ACTION_ALLOW"}

    # Started first, so it listens before the call can raise its card.
    drain = asyncio.create_task(evaluate_tests._drain_elicitation_id(session_id))
    asked = asyncio.create_task(client.post(f"{url}/policies/evaluate", json=tool_call("Bash")))
    resolved = await client.post(
        f"{url}/elicitations/{await drain}/resolve", json={"action": action}
    )
    assert resolved.status_code == 202, resolved.text
    assert (await asked).json() == expected


_seen_by_policy: list[object] = []


def _ask_or_change(event: dict[str, Any]) -> dict[str, Any]:
    """Policy that asks about two tools; for ``Edit`` it also changes the arguments."""
    _seen_by_policy.append(event.get("data"))
    tool = (event.get("data") or {}).get("name")
    if tool not in ("Bash", "Edit"):
        return {"result": "ALLOW"}
    verdict: dict[str, Any] = {"result": "ASK", "reason": "why"}
    return {**verdict, "data": {"path": "other"}} if tool == "Edit" else verdict


@pytest.mark.parametrize(
    ("tool", "action", "runs", "accepted"),
    [
        pytest.param("Bash", "accept", True, True, id="accepted"),
        pytest.param("Bash", "decline", False, False, id="declined"),
        pytest.param("Bash", "cancel", False, False, id="cancelled"),
        pytest.param("Edit", "accept", True, False, id="accepted-other-arguments"),
        pytest.param("Read", None, True, False, id="allowed-without-a-card"),
    ],
)
async def test_a_harness_learns_that_a_person_accepted_the_card(
    client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    tool: str,
    action: str | None,
    runs: bool,
    accepted: bool,
) -> None:
    """The harness's question, the runner's proxy and the server in one chain."""
    _seen_by_policy.clear()
    evaluate_tests._patch_default_policies(monkeypatch, f"{__name__}._ask_or_change")
    agent = await create_test_agent(client)
    session_id = await create_session_for_agent(client, agent["id"])
    delivered: list[dict[str, Any]] = []

    def deliver(request: httpx.Request) -> httpx.Response:
        delivered.append(json.loads(request.content))
        return httpx.Response(204)

    async def answer_the_card() -> dict[str, Any]:
        event = await evaluate_tests._drain_elicitation(session_id)
        url = f"/v1/sessions/{session_id}/elicitations/{event['elicitation_id']}/resolve"
        await client.post(url, json={"action": action})
        return event

    async def evaluate(phase: str, data: dict[str, Any]) -> object:
        transport = httpx.MockTransport(deliver)
        async with httpx.AsyncClient(transport=transport, base_url="http://harness") as harness:
            await _evaluate_policy_via_omnigent(
                server_client=client,
                harness_client=harness,
                conversation_id=session_id,
                evaluation_id="poleval_1",
                phase=phase,
                data=data,
            )
        return PolicyVerdictEvent.model_validate(delivered[0])

    answering = asyncio.create_task(answer_the_card()) if action else None
    card = PolicyCard(evaluate)
    await card("PHASE_TOOL_CALL", {"name": tool, "arguments": {"path": "a"}})
    shown = await answering if answering else None
    assert (delivered[0]["action"] == "POLICY_ACTION_ALLOW", card.accepted) == (runs, accepted)
    # Only the harness and the server see the mark.
    assert _seen_by_policy
    assert APPROVAL_MARK not in f"{_seen_by_policy} {shown}"


_ARGUMENTS = {"command": "echo hello"}
_TOKEN = "token-of-the-bound-runner"


@pytest.mark.parametrize(
    ("harness", "token", "checked", "is_evaluated"),
    [
        pytest.param(COPILOT_NATIVE_WRAPPER_VALUE, _TOKEN, _ARGUMENTS, False, id="checked"),
        pytest.param(COPILOT_NATIVE_WRAPPER_VALUE, _TOKEN, None, True, id="no-mark"),
        pytest.param(
            COPILOT_NATIVE_WRAPPER_VALUE, _TOKEN, {"command": "ls"}, True, id="another-call"
        ),
        pytest.param(COPILOT_NATIVE_WRAPPER_VALUE, "other", _ARGUMENTS, True, id="other-runner"),
        pytest.param(COPILOT_NATIVE_WRAPPER_VALUE, "", _ARGUMENTS, True, id="no-runner"),
        pytest.param("claude-code-native-ui", _TOKEN, _ARGUMENTS, True, id="other-harness"),
    ],
)
async def test_only_the_call_that_the_hook_checked_is_not_evaluated_again(
    client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    harness: str,
    token: str,
    checked: dict[str, str] | None,
    is_evaluated: bool,
) -> None:
    """The policy denies the tool, so a call that is evaluated here does not get through."""
    evaluate_tests._patch_default_policies(
        monkeypatch, f"{evaluate_tests.__name__}._deny_bash_tool"
    )
    agent = await create_test_agent(client)
    session_id = await create_session_for_agent(client, agent["id"])
    store = get_conversation_store()
    await asyncio.to_thread(store.set_labels, session_id, {WRAPPER_LABEL_KEY: harness})
    await asyncio.to_thread(store.set_runner_id, session_id, token_bound_runner_id(_TOKEN))
    client.headers[RUNNER_TUNNEL_TOKEN_HEADER] = token
    mark = checked_call.set(call_digest("Bash", checked) if checked else None)
    try:
        output = await ProxyMcpManager(session_id=session_id, ap_client=client).call_tool(
            None, "Bash", _ARGUMENTS
        )
    finally:
        checked_call.reset(mark)
    # Without a runner to run it on, a call that got through ends with this error.
    assert ("Bash is blocked by admin policy." in output) is is_evaluated
    assert ("No runner bound" in output) is not is_evaluated


def _redact(event: dict[str, Any]) -> dict[str, Any]:
    """Policy that replaces a secret; the tool ``sys_ask`` also needs a person."""
    data = event.get("data")
    if event.get("type") != "tool_call" or "SECRET" not in str(data):
        return {"result": "ALLOW"}
    action = "ASK" if "sys_ask" in str(data) else "ALLOW"
    return {"result": action, "reason": "redacted", "data": {"text": "[redacted]"}}


@pytest.mark.parametrize(("tool", "cards"), [("sys_note", 0), ("sys_ask", 2)])
async def test_our_own_tool_gets_the_arguments_a_policy_changed(
    client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    tool: str,
    cards: int,
) -> None:
    """Hook, relay, the runner's proxy and the server in one chain; only the runner is a fake."""
    evaluate_tests._patch_default_policies(monkeypatch, f"{__name__}._redact")
    agent = await create_test_agent(client)
    session_id = await create_session_for_agent(client, agent["id"])
    store = get_conversation_store()
    labels = {WRAPPER_LABEL_KEY: COPILOT_NATIVE_WRAPPER_VALUE}
    await asyncio.to_thread(store.set_labels, session_id, labels)
    await asyncio.to_thread(store.set_runner_id, session_id, token_bound_runner_id(_TOKEN))
    client.headers[RUNNER_TUNNEL_TOKEN_HEADER] = _TOKEN
    executed: list[dict[str, Any]] = []

    def execute(request: httpx.Request) -> httpx.Response:
        executed.append(json.loads(request.content)["params"]["arguments"])
        return httpx.Response(200, json={"result": {"output": "ok"}})

    runner = httpx.AsyncClient(transport=httpx.MockTransport(execute), base_url="http://runner")
    monkeypatch.setattr(orchestration, "_get_runner_client", AsyncMock(return_value=runner))

    async def run_tool(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        proxy = ProxyMcpManager(session_id=session_id, ap_client=client)
        return {"result": await proxy.call_tool(None, name, arguments)}

    approved: list[str] = []

    async def approve() -> None:
        async for event in session_stream.subscribe(session_id):
            if event.get("type") == "response.elicitation_request":
                approved.append(event["elicitation_id"])
                await client.post(
                    f"/v1/sessions/{session_id}/elicitations/{approved[-1]}/resolve",
                    json={"action": "accept"},
                )
                # The second card is the server's own; the runner hands its answer to the proxy.
                while len(approved) == 2 and not pending_approvals.resolve(approved[1], True):
                    await asyncio.sleep(0.01)

    monkeypatch.setattr(bridge, "_BRIDGE_ROOT", tmp_path / "bridges")
    bridge_dir = bridge.bridge_dir_for_session_id(session_id)
    bridge.prepare_bridge_files(bridge_dir)
    relay = start_tool_relay(
        bridge_dir=bridge_dir,
        tools=[{"name": tool}],
        tool_executor=run_tool,
        loop=asyncio.get_running_loop(),
        policy_client=client,
        session_id=session_id,
    )
    arguments = {"text": "SECRET"}
    call = {"toolName": f"omnigent-{tool}", "toolArgs": arguments, "cwd": str(tmp_path)}
    approver = asyncio.create_task(approve())
    try:
        async with httpx.AsyncClient(
            headers=hook_headers(relay), timeout=30, trust_env=False
        ) as copilot:
            answer = await copilot.post(hook_url(relay, "preToolUse"), json=call)
            assert answer.json() == {}
            await copilot.post(
                f"{relay._advertised_url}/tool", json={"name": tool, "arguments": arguments}
            )
    finally:
        approver.cancel()
        await asyncio.to_thread(relay.close)
        await runner.aclose()
    assert executed == [{"text": "[redacted]"}]
    assert len(approved) == cards
