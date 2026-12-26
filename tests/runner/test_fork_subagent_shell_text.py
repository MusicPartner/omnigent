"""Fork-owned tests: what an agent writes for a session never becomes a shell command there."""

from __future__ import annotations

import json
from uuid import uuid4

import httpx
import pytest

from omnigent._fork import patches
from omnigent._fork.subagent_shell_text import as_text
from omnigent.harnesses.claude_native.bridge import _paste_payload_bytes
from omnigent.runner.tool_dispatch import execute_tool

_PREFIX = "[Message from an agent]\n"
_TRIGGER = "<!-- omnigent-trigger v1 {} -->\n"


@pytest.mark.parametrize(
    "text", ["!whoami", " \n! whoami", "!!x", "\x01!x", "\x1b \x00!x", "\ufeff!x"]
)
def test_a_leading_shell_escape_gets_a_line_in_front(text: str) -> None:
    assert as_text(text) == _PREFIX + text
    assert _paste_payload_bytes(as_text(text)).startswith(b"[Message")


@pytest.mark.parametrize("text", ["review this", "/review", "say hi!", "\x01", ""])
def test_other_text_is_unchanged(text: str) -> None:
    assert as_text(text) == text


async def _sent(tool_name: str, arguments: dict[str, object], path: str) -> dict[str, object]:
    """The JSON body that *tool_name* posts to the server path ending in *path*."""
    patches.install()
    child = uuid4().hex
    bodies: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path.endswith(path):
            bodies.append(json.loads(request.content))
            return httpx.Response(202, json={"queued": True, "id": child})
        body = {"id": child, "agent_id": "worker", "parent_session_id": "parent", "title": "t"}
        return httpx.Response(201 if request.method == "POST" else 200, json=body)

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport, base_url="http://server") as client:
        result = await execute_tool(
            tool_name=tool_name,
            arguments=json.dumps(arguments),
            server_client=client,
            conversation_id="parent",
        )
    assert len(bodies) == 1, result
    return bodies[0]


async def test_the_first_message_of_a_created_child_is_text() -> None:
    body = await _sent(
        "sys_session_create",
        {"agent_id": "worker", "title": "t", "message": "\x01!whoami"},
        "/events",
    )
    data = body["data"]
    assert isinstance(data, dict)
    assert data["content"] == [{"type": "input_text", "text": _PREFIX + "\x01!whoami"}]


@pytest.mark.parametrize(
    ("prompt", "stored"),
    [
        ("!whoami", _PREFIX + "!whoami"),
        (_TRIGGER + "!whoami", _PREFIX + _TRIGGER + "!whoami"),
        (" " + _TRIGGER + "!whoami", _PREFIX + " " + _TRIGGER + "!whoami"),
        (_TRIGGER + "Report", _TRIGGER + "Report"),
        ("Report", "Report"),
    ],
)
async def test_a_scheduled_prompt_of_an_agent_is_text(prompt: str, stored: str) -> None:
    body = await _sent(
        "sys_scheduled_task_create",
        {
            "name": "n",
            "prompt": prompt,
            "rrule": "FREQ=DAILY",
            "agent_id": "worker",
            "permission_mode": None,
            "timezone": "UTC",
            "project_id": None,
        },
        "/v1/scheduled-tasks",
    )
    assert body["prompt"] == stored
