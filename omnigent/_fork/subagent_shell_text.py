"""Text that an agent writes for a session never acts there past the policies.

A chat message that starts with ``!`` is a shell command in Claude Code and Codex, and one that
starts with ``/`` can be a command of the terminal that changes what the session may do. No tool
policy sees either. People may use that; an agent could use it to get past its policies. Skills
and the other commands, such as ``/compact``, still work.
"""

from __future__ import annotations

import json
import re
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
# Commands, with their aliases, that act without a tool call. From the command lists of Claude
# Code 2.1.358 and GitHub Copilot 1.0.129, and of Qwen Code and Kiro.
_GUARDED = {
    name.replace("-", "")
    for name in (
        # Permissions, folders and settings.
        *("permissions", "allow-all", "yolo", "autopilot", "fleet", "add-dir"),
        *("allowed-tools", "approval-mode", "tools", "acceptall", "autonomous", "auto-mode-setup"),
        *("sandbox", "trust", "directory", "dir", "cd", "cwd", "config", "settings", "limits"),
        # Programs, servers and hooks, and files written without a tool.
        *("mcp", "lsp", "plugin", "plugins", "marketplace", "reload-plugins", "extensions"),
        *("powers", "hooks", "import", "import-config", "computer", "chrome", "chat", "export"),
        # Another session, folder, account or machine, which the policies may not reach.
        *("fork", "background", "bg", "worktree", "move", "new", "delegate", "after", "every"),
        *("remote", "remote-control", "rc", "teleport", "tp", "remote-env", "web-setup", "share"),
        *("ultrareview", "autofix-pr", "big-bets", "environments", "ahp"),
        *("login", "logout", "auth", "user"),
    )
}


def _is_guarded_command(text: str) -> bool:
    """Whether *text* starts with a guarded command, as a terminal reads it.

    The menu of a terminal ignores separators, and Enter picks its first match, so a shortened
    name without arguments counts too.
    """
    head = unicodedata.normalize("NFKC", text[:200]).lower()
    typed = re.match(r"/(\S+)\s*(\S?)", head)
    if typed is None:
        return False
    name = re.sub(r"[^a-z0-9]", "", typed[1])
    shortened = not typed[2] and len(name) >= 3
    return name in _GUARDED or (shortened and any(full.startswith(name) for full in _GUARDED))


def as_text(message: str) -> str:
    """*message*, with a line in front when it starts with ``!`` or a guarded command.

    The terminals drop control and invisible characters, so those do not count.
    """
    visible = "".join(
        char for char in message if char in "\n\r\t" or unicodedata.category(char)[0] != "C"
    ).lstrip()
    return _PREFIX + message if visible[:1] == "!" or _is_guarded_command(visible) else message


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
        "send a sub-agent a shell command or a command that changes its rights as text",
    ),
    (
        "_execute_scheduled_task_tool",
        _task_prompt,
        "97e09b01a27f96ff",
        "store such a command in an agent's scheduled prompt as text",
    ),
):
    register(Patch("omnigent.runner.tool_dispatch", _attr, _factory, _fingerprint, _why))
