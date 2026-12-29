"""What Claude's question hook does with the server's two empty answers."""

from __future__ import annotations

import asyncio
import io
import json
import sys
from pathlib import Path

import httpx
import pytest

from omnigent.harnesses.claude_native import hook
from omnigent.server.routes import sessions as sessions_route
from tests.budgets import budget
from tests.harnesses.claude_native.test_claude_native_hook import _prepare_permission_bridge
from tests.server.helpers import create_session_for_agent, create_test_agent
from tests.server.integration import test_sessions_permission_request_hook as upstream

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize("ending", ["timeout", "resolved-event"])
async def test_only_a_timed_out_question_moves_to_chat(
    client: httpx.AsyncClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    ending: str,
) -> None:
    """After a timeout Claude asks in chat; a resolved event leaves it to the terminal."""
    if ending == "timeout":
        monkeypatch.setattr(sessions_route, "_CLAUDE_NATIVE_PERMISSION_HOOK_TIMEOUT_S", 0.1)
    agent = await create_test_agent(client, "test-question-wait")
    session_id = await create_session_for_agent(client, agent["id"])
    payload = {
        **await upstream._claude_permission_payload("AskUserQuestion"),
        "tool_input": {"questions": [{"question": "Which fix?", "options": []}]},
    }
    card = asyncio.create_task(upstream._drain_until_elicitation(session_id))
    await asyncio.sleep(0.05)
    waiting = asyncio.create_task(
        client.post(f"/v1/sessions/{session_id}/hooks/permission-request", json=payload)
    )
    elicitation_id = (await card)["elicitation_id"]
    if ending == "resolved-event":
        event = {
            "type": "external_elicitation_resolved",
            "data": {"elicitation_id": elicitation_id},
        }
        (await client.post(f"/v1/sessions/{session_id}/events", json=event)).raise_for_status()
    answer = await asyncio.wait_for(waiting, timeout=budget(5.0))
    assert (answer.status_code, answer.content) == (200, b"")

    monkeypatch.setattr("omnigent.harnesses.claude_native.bridge._TRUSTED_PARENT", tmp_path)
    monkeypatch.setattr("omnigent.harnesses.claude_native.bridge._BRIDGE_ROOT", tmp_path / "root")
    monkeypatch.setattr(hook, "_post_hook_with_reattach", lambda *_args, **_options: answer)
    bridge_dir = _prepare_permission_bridge(tmp_path, session_id)
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    capsys.readouterr()

    assert hook.main(["permission-request", "--bridge-dir", str(bridge_dir)]) == 0

    output = capsys.readouterr().out
    if ending == "timeout":
        decision = json.loads(output)["hookSpecificOutput"]["decision"]
        assert decision["behavior"] == "deny"
        assert "normal chat message" in decision["message"]
    else:
        assert output == ""
