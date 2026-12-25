"""The policy answer says when a person approved, so that native Copilot does not ask again."""

from __future__ import annotations

import asyncio

import httpx
import pytest

from omnigent._wrapper_labels import COPILOT_NATIVE_WRAPPER_VALUE, WRAPPER_LABEL_KEY
from omnigent.runtime import get_conversation_store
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
