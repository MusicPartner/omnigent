"""The approval card and the Approve page get the whole call, so a cut command can be read."""

from __future__ import annotations

import asyncio

import httpx

from tests.server.helpers import create_session_for_agent, create_test_agent
from tests.server.integration.test_sessions_permission_request_hook import (
    _drain_until_elicitation,
    _post_approval,
)


async def test_copilot_permission_prompt_carries_a_long_commands_whole_input(
    client: httpx.AsyncClient,
) -> None:
    agent = await create_test_agent(
        client,
        "test-copilot-whole-input",
        executor={"type": "omnigent", "config": {"harness": "copilot-native"}},
    )
    session_id = await create_session_for_agent(client, agent["id"])
    payload = {
        "hook_event_name": "PermissionRequest",
        "tool_name": "powershell",
        "tool_input": {"command": "Write-Output " + "x" * 20_000},
        "_omnigent_elicitation_id": "elicit_copilot_" + "1" * 32,
    }

    drain_task = asyncio.create_task(_drain_until_elicitation(session_id))
    await asyncio.sleep(0.05)
    hook_task = asyncio.create_task(
        client.post(f"/v1/sessions/{session_id}/hooks/permission-request", json=payload)
    )
    event = await drain_task
    page = await client.get(f"/v1/sessions/{session_id}/elicitations/{event['elicitation_id']}")
    verdict = await _post_approval(client, session_id, event["elicitation_id"], "accept")
    assert verdict.status_code == 202, verdict.text
    await hook_task

    params = event["params"]
    assert payload["tool_input"]["command"] not in params["content_preview"]
    assert params["tool_input"] == payload["tool_input"], params
    sent = page.json()
    assert (sent["tool_name"], sent["tool_input"]) == (payload["tool_name"], payload["tool_input"])
