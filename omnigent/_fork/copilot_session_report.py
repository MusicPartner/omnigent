"""What an agent says about its own session while a turn runs: its to-do list, title and warnings.

Only the runner can reach the server, so the harness process hands them over on a frame that the
runner keeps to itself.
"""

from __future__ import annotations

import asyncio
import functools
import logging
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from omnigent._fork.copilot_mode_report import MODE_FRAME, post_mode
from omnigent._fork.copilot_modes import PLAN_LEFT
from omnigent.inner.executor import ExecutorEvent
from omnigent.native.session_todos import _MAX_TODOS
from omnigent.server.schemas import _SSEEventBase

if TYPE_CHECKING:
    import httpx

_logger = logging.getLogger(__name__)

SESSION_REPORT_FRAME = "harness.session_report"
WARNING_CODE = "copilot_warning"
TODOS_EVENT = "external_session_todos"
# The kind of the update that ``copilot_acp_live_mcp`` makes of the CLI's own events.
MCP_STARTUP_UPDATE = "omnigent_mcp_startup"
# The page forgets servers that still start then, as with Codex: a turn that was stopped does not
# say how their start ended.
_STARTUP_ENDS_S = 25.0
_READ_TIMEOUT_S = 5.0
_POST_TIMEOUT_S = 10.0
# So that the longest list still fits what the server takes in all, 256 KiB.
_MAX_TEXT_LENGTH = 300
# ACP names the first two; Copilot's own list is a table whose status is free text.
_STATUSES = {"in_progress": "in_progress", "completed": "completed", "done": "completed"}


@dataclass
class SessionReport(ExecutorEvent):
    """The agent's whole to-do list, or its title for the session; ``None`` is unchanged.

    :param commands: Whether the commands that it leaves running may have changed.
    :param notice: A warning of the agent's program, which is no part of the reply.
    :param mcp_startup: Every MCP server of the session with how far its start is.
    """

    todos: list[dict[str, str]] | None = None
    title: str | None = None
    commands: bool = False
    notice: str | None = None
    mcp_startup: dict[str, dict[str, str | None]] | None = None
    #: The size of the context window, as the program reports it.
    context_window: int | None = None
    #: What makes the notice one of its own; without it an equal notice is stored once.
    notice_about: str | None = None


class SessionReportFrame(_SSEEventBase):
    """Runner-only frame of a :class:`SessionReport`; never sent to clients."""

    type: Literal["harness.session_report"] = "harness.session_report"
    todos: list[dict[str, str]] | None = None
    title: str | None = None
    commands: bool = False
    notice: str | None = None
    mcp_startup: dict[str, dict[str, str | None]] | None = None
    context_window: int | None = None
    notice_about: str | None = None


def warning_text(message: object) -> str | None:
    """What the chat says about a warning of Copilot's program, ``None`` without a message."""
    from omnigent._fork.copilot_mcp_errors import without_secrets
    from omnigent.process_logging import redact_log_text

    if not isinstance(message, str) or not message.strip():
        return None
    # A warning can quote an address or a command line with a key in it.
    return f"GitHub Copilot warns: {redact_log_text(without_secrets(message.strip()))}"


def _todos(rows: Iterable[tuple[object, object]]) -> list[dict[str, str]]:
    """Return ``(text, status)`` rows as the server takes them, which refuses too long a list."""
    todos = []
    for text, status in rows:
        if isinstance(text, str) and text.strip():
            text = text.strip()[:_MAX_TEXT_LENGTH]
            known = _STATUSES.get(str(status), "pending")
            todos.append({"content": text, "status": known, "activeForm": text})
    return todos[:_MAX_TODOS]


def _title(value: object) -> SessionReport | None:
    return SessionReport(title=value) if isinstance(value, str) and value.strip() else None


async def sdk_report(session: Any, kind: str, data: Mapping[str, Any]) -> SessionReport | None:
    """What one Copilot SDK event says about the session, ``None`` for any other event."""
    if kind.endswith("SESSION_TITLE_CHANGED"):
        return _title(data.get("title"))
    if kind.endswith("SESSION_USAGE_INFO"):
        limit = data.get("tokenLimit")
        known = isinstance(limit, (int, float)) and limit > 0
        return SessionReport(context_window=int(limit)) if known else None
    if kind.endswith("SESSION_BACKGROUND_TASKS_CHANGED"):
        return SessionReport(commands=True)
    if kind.endswith("SESSION_WARNING"):
        notice = warning_text(data.get("message"))
        return SessionReport(notice=notice) if notice else None
    if not kind.endswith("SESSION_TODOS_CHANGED"):
        return None
    try:
        # The event is only a signal; the list is read from the session.
        result = await session.rpc.plan.read_sql_todos(timeout=_READ_TIMEOUT_S)
    except Exception:
        _logger.warning("could not read GitHub Copilot's to-do list", exc_info=True)
        return None
    return SessionReport(
        todos=_todos((row.title or row.description, row.status) for row in result.rows)
    )


def acp_report(update: Mapping[str, Any]) -> SessionReport | None:
    """What one ACP ``session/update`` says about the session, ``None`` for any other update."""
    kind = update.get("sessionUpdate")
    if kind == MCP_STARTUP_UPDATE:
        return SessionReport(mcp_startup=update["servers"])
    if kind == "session_info_update":
        return _title(update.get("title"))
    entries = update.get("entries")
    if kind != "plan" or not isinstance(entries, list):
        return None
    return SessionReport(
        todos=_todos((e.get("content"), e.get("status")) for e in entries if isinstance(e, dict))
    )


async def post_session_report(
    client: httpx.AsyncClient, *, session_id: str, report: Mapping[str, Any]
) -> None:
    """Give the server what *report* holds.

    A title takes the place of the one made from the first message only, never of a name that a
    person chose; an equal notice is stored once. Best effort: a failure is logged and never
    raised into the turn.
    """
    from omnigent._fork.background_commands import runner_commands
    from omnigent._fork.held_posts import post_latest
    from omnigent._fork.launch_notes import post_note

    if report.get("commands") and (commands := runner_commands()):
        commands.watch(session_id)
    if notice := report.get("notice"):
        about = report.get("notice_about") or notice
        await post_note(client, session_id, code=WARNING_CODE, note=notice, about=about)
    posts: list[tuple[str, str, dict[str, Any]]] = []
    if report.get("todos") is not None:
        data = {"todos": report["todos"]}
        posts.append(("to-do list", "events", {"type": TODOS_EVENT, "data": data}))
    if title := " ".join(str(report.get("title") or "").split()):
        posts.append(("title", "auto-title", {"title": title}))
    if (servers := report.get("mcp_startup")) is not None:
        posts.append(("MCP startup", "events", _startup_body(servers)))

    async def send(route: str, body: dict[str, Any], after_s: float = 0.0) -> httpx.Response:
        await asyncio.sleep(after_s)
        return await client.post(
            f"/v1/sessions/{session_id}/{route}", json=body, timeout=_POST_TIMEOUT_S
        )

    for kind, route, body in posts:
        await post_latest(
            session_id, kind, functools.partial(send, route, body), budget_s=_POST_TIMEOUT_S
        )
    if servers is not None:
        ended = {name: each for name, each in servers.items() if each["status"] != "starting"}
        await post_latest(
            session_id,
            "end of MCP startup",
            functools.partial(send, "events", _startup_body(ended), _STARTUP_ENDS_S),
            budget_s=0,
        )


def _startup_body(servers: Mapping[str, Any]) -> dict[str, Any]:
    from omnigent._fork.copilot_mcp_errors import without_secrets

    shown = {
        name: {**each, "error": without_secrets(each["error"])} if each["error"] else each
        for name, each in servers.items()
    }
    return {"type": "external_mcp_startup", "data": {"servers": shown}}


def post_harness_frame(
    client: httpx.AsyncClient,
    session_id: str,
    event: Mapping[str, Any],
    chains: dict[str, asyncio.Task[object]],
    tasks: list[asyncio.Task[object]],
) -> bool:
    """Send a frame that the runner keeps to the server; ``False`` for any other *event*.

    In stream order, per kind of frame: the last one is the current one.
    """
    kind = event.get("type")
    if kind == SESSION_REPORT_FRAME:
        post = post_session_report(client, session_id=session_id, report=event)
    elif kind == MODE_FRAME:
        if left := event.get(PLAN_LEFT) is True:
            from omnigent._fork.copilot_running_mode import note_plan_left

            note_plan_left(session_id)
        post = post_mode(client, session_id, event.get("permission_mode"), left)
    else:
        return False

    from omnigent.runner.acp_subagent_sessions import _chain_acp_subagent_post

    chains[kind] = _chain_acp_subagent_post(chains.get(kind), post)
    tasks.append(chains[kind])
    return True
