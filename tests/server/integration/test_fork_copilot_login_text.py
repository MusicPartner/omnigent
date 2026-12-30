"""``/login`` from the web page says where to sign in to a Copilot terminal."""

from __future__ import annotations

import httpx
import pytest

from tests.server.helpers import create_test_agent


@pytest.mark.asyncio
@pytest.mark.parametrize("command", ["/login", "/logout"])
async def test_a_copilot_terminal_refuses_a_sign_in_from_the_page(
    client: httpx.AsyncClient, command: str
) -> None:
    """Typed into the pane it would open a question there and hold up the next messages."""
    agent = await create_test_agent(
        client,
        name="copilot-native-ui",
        executor={"type": "omnigent", "config": {"harness": "copilot-native"}},
    )
    created = await client.post(
        "/v1/sessions",
        json={
            "agent_id": agent["id"],
            "labels": {"omnigent.ui": "terminal", "omnigent.wrapper": "copilot-native-ui"},
        },
    )
    assert created.status_code == 201, created.text

    response = await client.post(
        f"/v1/sessions/{created.json()['id']}/events",
        json={
            "type": "message",
            "data": {"role": "user", "content": [{"type": "input_text", "text": command}]},
        },
    )

    assert response.status_code == 400, response.text
    message = response.json()["error"]["message"]
    assert message.startswith("GitHub Copilot's /login and /logout")
    assert "omni setup" in message
