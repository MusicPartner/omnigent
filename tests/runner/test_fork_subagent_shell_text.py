"""Fork-owned tests: what an agent writes for a session never acts there past the policies."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from omnigent._fork import patches
from omnigent._fork.copilot_modes import MODE_COMMANDS
from omnigent._fork.subagent_shell_text import as_text
from omnigent.entities import ScheduledTask
from omnigent.harnesses.claude_native.bridge import _paste_payload_bytes
from omnigent.runner import subagent_work
from omnigent.runner.tool_dispatch import execute_tool
from omnigent.server.scheduled.fire import _prompt_event
from omnigent.server.scheduled.source_session import run_prompt_text

_PREFIX = "[Message from an agent]\n"
_TRIGGER = "<!-- omnigent-trigger v1 {} -->\n"
_CHILD = "c" * 32
_TASK = "a" * 32


@pytest.mark.parametrize(
    "text", ["!whoami", " \n! whoami", "!!x", "\x01!x", "\x1b \x00!x", "\ufeff!x"]
)
def test_a_leading_shell_escape_gets_a_line_in_front(text: str) -> None:
    assert as_text(text) == _PREFIX + text
    assert _paste_payload_bytes(as_text(text)).startswith(b"[Message")


@pytest.mark.parametrize(
    "text",
    [
        *MODE_COMMANDS,
        "/allow-all on",
        "/add-dir C:/",
        "/mcp add x -- x.exe",
        "/plugin install x@y",
        "/config permissions.defaultMode=bypassPermissions",
        "/after 1s /allow-all",
        "/tools trust-all",
        " \n/YOLO",
        # Terminals drop these characters, ignore separators and complete a lone short name.
        "\ufeff/permissions",
        "/per\x01mis\x1csions show",
        "/adddir C:/",
        "/allow",
        "\uff0fpermissions",
    ],
)
def test_a_command_that_changes_what_a_session_may_do_gets_a_line_in_front(text: str) -> None:
    assert as_text(text) == _PREFIX + text


@pytest.mark.parametrize(
    "text",
    [
        *("review this", "/review", "say hi!", "\x01", "", "/"),
        *("/compact", "/clear", "/model opus", "/effort high", "/goal ship it", "/init", "/plan"),
        *("/my-skill /permissions", "/configure-ci now", "/mcp__docs__search x", "/add a test"),
        *("/usr/bin/env is missing", "Run /permissions yourself"),
    ],
)
def test_other_text_is_unchanged(text: str) -> None:
    assert as_text(text) == text


async def _sent(tool_name: str, arguments: dict[str, object], path: str) -> dict[str, object]:
    """The JSON body that *tool_name* posts to the server path ending in *path*."""
    patches.install()
    bodies: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method in ("POST", "PATCH") and request.url.path.endswith(path):
            bodies.append(json.loads(request.content))
            return httpx.Response(202, json={"queued": True, "id": _CHILD})
        body = {"id": _CHILD, "agent_id": "worker", "parent_session_id": "parent", "title": "t"}
        return httpx.Response(201 if request.method == "POST" else 200, json=body)

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport, base_url="http://server") as client:
        try:
            result = await execute_tool(
                tool_name=tool_name,
                arguments=json.dumps(arguments),
                server_client=client,
                conversation_id="parent",
                session_inbox=asyncio.Queue(),
            )
        finally:
            subagent_work.unregister_child_session(_CHILD)
            subagent_work.unregister_subagent_work(_CHILD)
            subagent_work._session_inboxes_ref.pop("parent", None)
    assert len(bodies) == 1, result
    return bodies[0]


@pytest.mark.parametrize("text", ["\x01!whoami", "/allow-all"])
@pytest.mark.parametrize(
    ("tool_name", "arguments", "key"),
    [
        ("sys_session_create", {"agent_id": "worker", "title": "t"}, "message"),
        ("sys_session_send", {"session_id": _CHILD}, "args"),
    ],
)
async def test_a_message_to_a_child_is_text(
    tool_name: str, arguments: dict[str, object], key: str, text: str
) -> None:
    body = await _sent(tool_name, {**arguments, key: text}, "/events")
    data = body["data"]
    assert isinstance(data, dict)
    assert data["content"] == [{"type": "input_text", "text": _PREFIX + text}]


@pytest.mark.parametrize(
    ("prompt", "stored"),
    [
        ("!whoami", _PREFIX + "!whoami"),
        (_TRIGGER + "/add-dir /", _PREFIX + _TRIGGER + "/add-dir /"),
        (_TRIGGER + "!whoami", _PREFIX + _TRIGGER + "!whoami"),
        (" " + _TRIGGER + "!whoami", _PREFIX + " " + _TRIGGER + "!whoami"),
        (_TRIGGER + "Report", _TRIGGER + "Report"),
        ("Report", "Report"),
    ],
)
@pytest.mark.parametrize(
    ("tool_name", "target", "path"),
    [
        ("sys_scheduled_task_create", {"project_id": None}, "/v1/scheduled-tasks"),
        (
            "sys_scheduled_task_update",
            {"scheduled_task_id": _TASK},
            f"/v1/scheduled-tasks/{_TASK}",
        ),
    ],
)
async def test_a_scheduled_prompt_of_an_agent_is_text(
    tool_name: str, target: dict[str, object], path: str, prompt: str, stored: str
) -> None:
    body = await _sent(
        tool_name,
        {
            **target,
            "name": "n",
            "prompt": prompt,
            "rrule": "FREQ=DAILY",
            "agent_id": "worker",
            "permission_mode": None,
            "timezone": "UTC",
        },
        path,
    )
    assert body["prompt"] == stored

    # A run in a copy of a source session trims the prompt before the server sends it.
    for source_session_id in (None, "source"):
        task = ScheduledTask(
            id=_TASK,
            name="n",
            prompt=stored,
            rrule="FREQ=DAILY",
            user_id=None,
            agent_id="worker",
            timezone="UTC",
            created_at=0,
            source_session_id=source_session_id,
        )
        sent = _prompt_event(run_prompt_text(task)).data["content"][0]["text"]
        assert as_text(sent) == sent
        assert ("!whoami" in sent) == ("!whoami" in prompt)
