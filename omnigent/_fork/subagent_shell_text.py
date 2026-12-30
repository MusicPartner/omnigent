"""Text that an agent writes for a session never acts there past the policies.

A chat message that starts with ``!`` is a shell command in Claude Code and Codex, and one that
starts with ``/`` can be a command of the terminal that changes what the session may do. No tool
policy sees either. People may use that; an agent could use it to get past its policies.

GitHub Copilot's terminal takes a lone short or misspelled command as the nearest one (``/yloo``
allows everything), and Claude Code's completes a short one. So these two get a command from an
agent only if it is exactly one of a few harmless ones, or a skill of the session. Codex gets its
messages without a terminal, and Copilot over ACP or its SDK corrects nothing: there, and in
other harnesses, only the guarded commands become text.
"""

from __future__ import annotations

import json
import logging
import re
import unicodedata
import urllib.parse
from collections.abc import Awaitable, Callable, Iterable, Set
from contextvars import ContextVar
from functools import wraps
from types import ModuleType
from typing import TYPE_CHECKING, Any
from weakref import WeakKeyDictionary

from omnigent._fork.patches import Patch, register

if TYPE_CHECKING:
    import httpx

    from omnigent.spec.types import SkillSpec

_logger = logging.getLogger(__name__)

_PREFIX = "[Message from an agent]\n"
# The commands of a terminal that an agent may use, spelled exactly like this.
_HARMLESS = {
    "claude-native": {
        *("clear", "compact", "context", "goal", "init", "review"),
    },
    # Its ``/goal`` starts autopilot. After ``/clear`` the chat goes on in a new session, which a
    # sub-agent's cannot: whoever started it would hear nothing more.
    "copilot-native": {"compact", "context", "init", "review", "usage"},
}
# Copilot corrects only a command without arguments.
_NO_ARGUMENTS = " (no arguments)"
# How the runner itself finds a session's skills, by its client of the server.
_RUNNER_SKILLS: WeakKeyDictionary[
    httpx.AsyncClient, Callable[[str], Awaitable[list[SkillSpec]]]
] = WeakKeyDictionary()
# What the tool call that is running has to tell its agent.
_notes: ContextVar[list[str] | None] = ContextVar("subagent_text_notes", default=None)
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
        # They also become the person's default for new sessions.
        *("model", "effort"),
        # Programs, servers and hooks, and files written without a tool.
        *("mcp", "lsp", "plugin", "plugins", "marketplace", "reload-plugins", "extensions"),
        *("powers", "hooks", "import", "import-config", "computer", "chrome", "chat", "export"),
        # Another session, folder, account or machine, which the policies may not reach.
        *("fork", "background", "bg", "worktree", "move", "new", "delegate", "after", "every"),
        *("remote", "remote-control", "rc", "teleport", "tp", "remote-env", "web-setup", "share"),
        *("ultrareview", "autofix-pr", "big-bets", "environments", "ahp"),
        *("login", "logout", "auth", "user", "resume", "session", "rewind"),
        # What the program loads, keeps or sends to its maker.
        *("skills", "experimental", "memory", "update", "feedback", "collect-debug-logs"),
    )
}


def _guarded(harness: str | None) -> Set[str]:
    """The guarded commands of a session on *harness*."""
    # An ACP session does not always name its agent, so each one counts as Copilot here.
    copilot = (harness or "").partition(":")[0] in ("copilot", "copilot-native", "acp")
    return _GUARDED | {"goal"} if copilot else _GUARDED  # its /goal starts autopilot


def _is_guarded_command(text: str, shortest: int = 3, guarded: Set[str] = _GUARDED) -> bool:
    """Whether *text* starts with a guarded command, as a terminal reads it.

    The menu of a terminal ignores separators, and Enter picks its first match, so a shortened
    name without arguments counts too, from *shortest* letters on.
    """
    head = unicodedata.normalize("NFKC", text[:200]).lower()
    typed = re.match(r"/(\S+)\s*(\S?)", head)
    if typed is None:
        return False
    name = re.sub(r"[^a-z0-9]", "", typed[1])
    shortened = not typed[2] and len(name) >= shortest
    return name in guarded or (shortened and any(full.startswith(name) for full in guarded))


def _visible(message: str) -> str:
    """*message* as the terminals read it: they drop control and invisible characters."""
    return "".join(
        char for char in message if char in "\n\r\t" or unicodedata.category(char)[0] != "C"
    ).lstrip()


def as_text(message: str, harness: str | None = None) -> str:
    """*message*, with a line in front when it starts with ``!`` or a guarded command."""
    visible = _visible(message)
    guarded = visible[:1] == "!" or _is_guarded_command(visible, guarded=_guarded(harness))
    return _PREFIX + message if guarded else message


def _may_be_command(message: str) -> bool:
    """Whether *message* starts with ``/`` and a word that is not a path."""
    word = re.match(r"/(\S+)", unicodedata.normalize("NFKC", _visible(message)[:200]))
    return word is not None and "/" not in word[1].rstrip("/")


def for_terminal(message: str, harness: str | None, skills: Set[str]) -> str:
    """*message* of an agent as the terminal of *harness* may get it.

    :param harness: The harness of the session, or ``None`` when nobody can tell.
    :param skills: The names of the skills that the session has.
    """
    if (harness and harness not in _HARMLESS) or not _may_be_command(message):
        return as_text(message, harness)
    typed = re.match(r"\s*/(\S+)\s*(\S?)", message)
    name, arguments = typed.groups() if typed else ("", "")
    harmless = _HARMLESS[harness] if harness else set.intersection(*_HARMLESS.values())
    if name in harmless:
        return message
    # A skill file can be newer than the skills that the program has loaded. Its name must then
    # not be taken for a command.
    guarded = _guarded(harness or "copilot")
    if name not in skills or _is_guarded_command(message.lstrip(), 1, guarded):
        return _PREFIX + message
    return message if harness == "claude-native" or arguments else message.rstrip() + _NO_ARGUMENTS


async def _read(client: httpx.AsyncClient, path: str, **params: str) -> dict[str, object]:
    """The JSON object at *path* of the server, empty when it gives none."""
    import httpx

    try:
        response = await client.get(path, params=params, timeout=30.0)
        body = response.json() if response.status_code == 200 else None
    except (httpx.HTTPError, ValueError):
        body = None
    return body if isinstance(body, dict) else {}


async def _session(client: httpx.AsyncClient, session_id: str) -> dict[str, object]:
    path = f"/v1/sessions/{urllib.parse.quote(session_id, safe='')}"
    return await _read(client, path, include_items="false", include_liveness="false")


async def _skills(client: httpx.AsyncClient, session_id: str) -> set[str]:
    """The names of the session's skills, empty when no list could be read.

    The server has no list for a sub-agent, which has no host and folder of its own there. The
    runner knows its folder.
    """
    listed = (await _read(client, "/v1/skills", session_id=session_id)).get("skills")
    if isinstance(listed, list):
        names: Iterable[object] = (row.get("name") for row in listed if isinstance(row, dict))
    elif find := _RUNNER_SKILLS.get(client):
        try:
            names = [skill.name for skill in await find(session_id)]
        except Exception:  # the message still goes, as text
            _logger.warning("Could not list the skills of session %s", session_id, exc_info=True)
            names = ()
    else:
        names = ()
    return {name for name in names if isinstance(name, str)}


def _note(message: str, sent: str, harness: str | None, skills: Set[str]) -> str | None:
    """What the agent that wrote *message* has to know when its command became text."""
    if not sent.startswith(_PREFIX) or not _may_be_command(message):
        return None
    why = (
        "it is not a skill there, or not a command that an agent may use"
        if skills or as_text(message, harness) == sent
        else "no skills were found there, or no list of them could be read"
    )
    command = _visible(message).split()[0][:80]
    return f"`{command}` arrives as plain text and does not run: {why}."


def _harness(session: dict[str, object]) -> str | None:
    return harness if isinstance(harness := session.get("harness"), str) else None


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
        texts = [text for block in content if isinstance(text := block.get("text"), str)]
        harness, skills = None, set()
        if any(map(_may_be_command, texts)):
            harness = _harness(await _session(server_client, session_id))
            if harness is None or harness in _HARMLESS:
                skills = await _skills(server_client, session_id)
        blocks = [
            {**block, "text": for_terminal(text, harness, skills)}
            if isinstance(text := block.get("text"), str)
            else block
            for block in content
        ]
        response = await original(server_client, session_id, content=blocks, created_by=created_by)
        if (notes := _notes.get()) is not None and response.status_code < 400:
            found = (
                _note(text, for_terminal(text, harness, skills), harness, skills) for text in texts
            )
            notes.extend(note for note in found if note)
        return response

    return post


def _with_note(result: str, note: str) -> str:
    """The *result* of a tool with *note* in it, unless the tool failed."""
    try:
        handle = json.loads(result)
    except ValueError:
        return result
    if not isinstance(handle, dict) or "error" in handle:
        return result
    return json.dumps({**handle, "note": note})


def _tells_the_agent(
    original: Callable[..., Awaitable[str]], _module: ModuleType
) -> Callable[..., Awaitable[str]]:
    @wraps(original)
    async def execute(*args: object, **options: object) -> str:
        notes: list[str] = []
        token = _notes.set(notes)
        try:
            result = await original(*args, **options)
        finally:
            _notes.reset(token)
        return _with_note(result, " ".join(notes)) if notes else result

    return execute


async def _is_stored(client: httpx.AsyncClient | None, args: dict[str, Any]) -> bool:
    """Whether the scheduled task has this prompt already, for the same agent.

    An agent that only renames a person's task sends the prompt along unchanged.
    """
    task_id = args.get("scheduled_task_id")
    if client is None or not isinstance(task_id, str):
        return False
    task = await _read(client, f"/v1/scheduled-tasks/{urllib.parse.quote(task_id, safe='')}")
    agent = task.get("agent_id")
    return task.get("prompt") == args["prompt"] and args.get("agent_id", agent) == agent


def _remember_runner_skills(
    original: Callable[..., None], _module: ModuleType
) -> Callable[..., None]:
    @wraps(original)
    def register_routes(app: object, **options: Any) -> None:
        _RUNNER_SKILLS[options["server_client"]] = options["_resolve_session_skills"]
        original(app, **options)

    return register_routes


def _task_prompt(
    original: Callable[..., Awaitable[str]], _module: ModuleType
) -> Callable[..., Awaitable[str]]:
    @wraps(original)
    async def execute(
        tool_name: str,
        arguments: str,
        *,
        server_client: httpx.AsyncClient | None,
        conversation_id: str | None = None,
        **options: object,
    ) -> str:
        note = None
        if tool_name in _TASK_WRITES:
            from omnigent.server.scheduled.schedule import strip_trigger_header

            try:
                args = json.loads(arguments)
            except ValueError:
                args = None  # the tool itself reports it
            if isinstance(args, dict) and isinstance(prompt := args.get("prompt"), str):
                # A run sends the prompt without blanks around it and without its trigger line.
                sent = strip_trigger_header(prompt.strip())
                harness, skills = None, set()
                if server_client and conversation_id and _may_be_command(sent):
                    # The run is a new session, most often of this session's own agent.
                    own = await _session(server_client, conversation_id)
                    if args.get("agent_id") == own.get("agent_id"):
                        harness = _harness(own)
                    skills = await _skills(server_client, conversation_id)
                safe = for_terminal(sent, harness, skills)
                if safe != sent and await _is_stored(server_client, args):
                    safe = sent
                note = _note(sent, safe, harness, skills)
                if safe.startswith(_PREFIX):
                    arguments = json.dumps({**args, "prompt": _PREFIX + prompt})
                elif safe != sent:
                    arguments = json.dumps({**args, "prompt": prompt.rstrip() + _NO_ARGUMENTS})
        result = await original(
            tool_name,
            arguments,
            server_client=server_client,
            conversation_id=conversation_id,
            **options,
        )
        return _with_note(result, note) if note else result

    return execute


for _module, _attr, _factory, _fingerprint, _why in (
    (
        "omnigent.runner.tool_dispatch",
        "_post_child_message_event",
        _child_message,
        "689fba49d14738d8",
        "send a sub-agent a shell command or a command that changes its rights as text",
    ),
    (
        "omnigent.runner.tool_dispatch",
        "_execute_subagent_tool",
        _tells_the_agent,
        "11908e29fe630347",
        "tell an agent when its command reached the sub-agent as text",
    ),
    (
        "omnigent.runner.tool_dispatch",
        "_execute_session_create",
        _tells_the_agent,
        "10c1718b5caac49f",
        "tell an agent when its command reached the new session as text",
    ),
    (
        "omnigent.runner.tool_dispatch",
        "_execute_scheduled_task_tool",
        _task_prompt,
        "97e09b01a27f96ff",
        "store such a command in an agent's scheduled prompt as text",
    ),
    (
        "omnigent.runner.app",
        "register_model_option_routes",
        _remember_runner_skills,
        "46ce61e53bb1e696",
        "find the skills of a sub-agent, for which the server has no list",
    ),
):
    register(Patch(_module, _attr, _factory, _fingerprint, _why))
