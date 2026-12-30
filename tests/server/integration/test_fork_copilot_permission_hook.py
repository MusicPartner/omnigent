"""Fork cases for copilot-native's permission hook, kept out of the upstream test module."""

from __future__ import annotations

import asyncio

import httpx
import pytest

from tests.server.helpers import create_session_for_agent as _create_session
from tests.server.helpers import create_test_agent, start_session_stream_collector
from tests.server.integration import test_sessions_permission_request_hook as upstream

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize(
    ("action", "offered", "decision"),
    [
        ("accept", False, {"behavior": "allow"}),
        ("accept", True, {"behavior": "allow", "remember": True}),
        ("decline", True, {"behavior": "deny", "message": "Not now"}),
    ],
)
async def test_copilot_permission_request_hook_round_trip(
    client: httpx.AsyncClient, action: str, offered: bool, decision: dict[str, object]
) -> None:
    """Copilot's approval hook gets a GitHub Copilot card and the web verdict."""
    agent = await create_test_agent(
        client,
        "test-permission-copilot",
        executor={"type": "omnigent", "config": {"harness": "copilot-native"}},
    )
    session_id = await _create_session(client, agent["id"])
    elicitation_id = "elicit_copilot_" + "0" * 32
    payload = {
        "hook_event_name": "PermissionRequest",
        "tool_name": "bash",
        "tool_input": {"command": "ls"},
        "_omnigent_elicitation_id": elicitation_id,
        **({"remember_tool": "bash"} if offered else {}),
    }
    collector = await start_session_stream_collector(session_id)
    try:
        hook_task = asyncio.create_task(
            client.post(f"/v1/sessions/{session_id}/hooks/permission-request", json=payload)
        )
        event = await collector.next_event()
        while event["type"] != "response.elicitation_request":
            event = await collector.next_event()
    finally:
        await collector.stop()
    assert event["elicitation_id"] == elicitation_id
    assert event["params"]["message"] == "GitHub Copilot wants to call **bash**"
    assert event["params"]["policy_name"] == "copilot_native_permission"
    assert event["params"].get("remember_scope") == ({"tool": "bash"} if offered else None)
    # Sent also where it was not offered: it must count only on a card that offers it.
    verdict = await upstream._post_approval(
        client, session_id, elicitation_id, action, {"feedback": "Not now", "remember": True}
    )
    assert verdict.status_code == 202, verdict.text
    resp = await hook_task
    assert resp.status_code == 200, resp.text
    assert resp.json()["hookSpecificOutput"]["decision"] == decision


@pytest.mark.parametrize(
    ("harness", "hook_vendor"), [("copilot-native", "claude"), ("claude-native", "copilot")]
)
async def test_permission_request_hook_rejects_mismatched_copilot_harness(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch, harness: str, hook_vendor: str
) -> None:
    """The upstream mismatch check also holds between Copilot's and Claude's hooks."""
    await upstream.test_permission_request_hook_rejects_mismatched_native_harness(
        client, monkeypatch, harness, {}, None, hook_vendor
    )


@pytest.mark.parametrize(
    ("content", "interrupts"), [({"feedback": "Split step 2"}, False), (None, True)]
)
async def test_a_plan_sent_back_with_feedback_goes_on_in_the_same_turn(
    client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    content: dict[str, object] | None,
    interrupts: bool,
) -> None:
    from omnigent.server.routes.sessions import routes_hooks

    forwarded: list[object] = []

    async def record(_session_id: str, _router: object, event: object, **_: object) -> None:
        forwarded.append(event)

    monkeypatch.setattr(routes_hooks, "_forward_session_change_to_runner", record)
    agent = await create_test_agent(client, "test-copilot-plan")
    session_id = await _create_session(client, agent["id"])
    plan = {"plan": "- first step"}
    payload = {
        "elicitation_id": "elicit_copilot_plan_1",
        "policy_name": "copilot_native_plan",
        "exit_plan_mode": plan,
    }
    collector = await start_session_stream_collector(session_id)
    try:
        hook = asyncio.create_task(
            client.post(f"/v1/sessions/{session_id}/hooks/native-permission-request", json=payload)
        )
        event = await collector.next_event()
        while event["type"] != "response.elicitation_request":
            event = await collector.next_event()
    finally:
        await collector.stop()
    assert event["params"]["exit_plan_mode"] == plan
    # Auto mode is a right that only Claude Code has, so the card must not offer it.
    assert not event["params"].get("allow_all_edits")
    verdict = await upstream._post_approval(
        client, session_id, event["elicitation_id"], "decline", content
    )
    assert verdict.status_code == 202, verdict.text
    answer = (await hook).json()
    assert answer == {"action": "decline", **({"content": content} if content else {})}
    assert forwarded == ([{"type": "interrupt"}] if interrupts else [])
