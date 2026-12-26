"""Text that an agent writes for a session never runs there as a shell command.

A chat message that starts with ``!`` is a shell command in Claude Code and Codex, and no
tool policy sees it. People may use that; an agent could use it to get past its policies.
"""

from __future__ import annotations

import json
import unicodedata
from collections.abc import Awaitable, Callable
from functools import wraps
from types import ModuleType
from typing import TYPE_CHECKING

from omnigent._fork.patches import Patch, register

if TYPE_CHECKING:
    import httpx

_PREFIX = "[Message from an agent]\n"
_TASK_WRITES = ("sys_scheduled_task_create", "sys_scheduled_task_update")


def as_text(message: str) -> str:
    """*message*, with a line in front when its first visible character is ``!``.

    The terminals drop control characters, so ``!`` also counts behind those.
    """
    for char in message:
        if char.isspace() or unicodedata.category(char).startswith("C"):
            continue
        return _PREFIX + message if char == "!" else message
    return message


def _child_message(
    original: Callable[..., Awaitable[httpx.Response]], _module: ModuleType
) -> Callable[..., Awaitable[httpx.Response]]:
    @wraps(original)
    async def post(
        server_client: httpx.AsyncClient,
        session_id: str,
        *,
        content: list[dict[str, object]],
        created_by: str | None,
    ) -> httpx.Response:
        blocks = [
            {**block, "text": as_text(text)}
            if isinstance(text := block.get("text"), str)
            else block
            for block in content
        ]
        return await original(server_client, session_id, content=blocks, created_by=created_by)

    return post


def _task_prompt(
    original: Callable[..., Awaitable[str]], _module: ModuleType
) -> Callable[..., Awaitable[str]]:
    @wraps(original)
    async def execute(tool_name: str, arguments: str, **options: object) -> str:
        if tool_name in _TASK_WRITES:
            from omnigent.server.scheduled.schedule import strip_trigger_header

            try:
                args = json.loads(arguments)
            except ValueError:
                args = None  # the tool itself reports it
            if isinstance(args, dict) and isinstance(prompt := args.get("prompt"), str):
                # A run sends the prompt without blanks around it and without its trigger line.
                sent = strip_trigger_header(prompt.strip())
                if as_text(sent) != sent:
                    arguments = json.dumps({**args, "prompt": _PREFIX + prompt})
        return await original(tool_name, arguments, **options)

    return execute


for _attr, _factory, _fingerprint, _why in (
    (
        "_post_child_message_event",
        _child_message,
        "689fba49d14738d8",
        "send a sub-agent message that starts with `!` as text, not as a shell command",
    ),
    (
        "_execute_scheduled_task_tool",
        _task_prompt,
        "97e09b01a27f96ff",
        "store an agent's scheduled prompt that starts with `!` as text, not as a shell command",
    ),
):
    register(Patch("omnigent.runner.tool_dispatch", _attr, _factory, _fingerprint, _why))
