"""What an agent says about its own session while a turn runs: its to-do list, title and warnings.

Only the runner can reach the server, so the harness process hands them over on a frame that the
runner keeps to itself.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from omnigent.inner.executor import ExecutorEvent
from omnigent.native.session_todos import _MAX_TODOS
from omnigent.server.schemas import _SSEEventBase

if TYPE_CHECKING:
    import httpx

_logger = logging.getLogger(__name__)

SESSION_REPORT_FRAME = "harness.session_report"
WARNING_CODE = "copilot_warning"
_READ_TIMEOUT_S = 5.0
_POST_TIMEOUT_S = 10.0
# So that the longest list still fits what the server takes in all, 256 KiB.
_MAX_TEXT_LENGTH = 300
# ACP names the first two; Copilot's own list is a table whose status is free text.
_STATUSES = {"in_progress": "in_progress", "completed": "completed", "done": "completed"}


@dataclass
class SessionReport(ExecutorEvent):
    """The agent's whole to-do list, or its title for the session; ``None`` is unchanged.

    :param notice: A warning of the agent's program, which is no part of the reply.
    """

    todos: list[dict[str, str]] | None = None
    title: str | None = None
    notice: str | None = None


class SessionReportFrame(_SSEEventBase):
    """Runner-only frame of a :class:`SessionReport`; never sent to clients."""

    type: Literal["harness.session_report"] = "harness.session_report"
    todos: list[dict[str, str]] | None = None
    title: str | None = None
    notice: str | None = None


def warning_text(message: object) -> str | None:
    """What the chat says about a warning of Copilot's program, ``None`` without a message."""
    if not isinstance(message, str) or not message.strip():
        return None
    return f"GitHub Copilot warns: {message.strip()}"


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
    """Give the server *report*, best effort: see :func:`store_session_report`."""
    await store_session_report(client, session_id=session_id, report=report)


async def store_session_report(
    client: httpx.AsyncClient, *, session_id: str, report: Mapping[str, Any]
) -> bool:
    """Give the server the to-do list, the title and the notice of *report*.

    A title takes the place of the one made from the first message only, never of a name that a
    person chose; an equal notice is stored once. A failure is logged and never raised into
    the turn.

    :returns: Whether the server has the list and the title now.
    """
    import httpx

    from omnigent._fork.launch_notes import post_note
    from omnigent.util.http_retry import wait_out_rate_limits

    if notice := report.get("notice"):
        await post_note(client, session_id, code=WARNING_CODE, note=notice, about=notice)
    posts: list[tuple[str, dict[str, Any]]] = []
    if report.get("todos") is not None:
        data = {"todos": report["todos"]}
        posts.append(("events", {"type": "external_session_todos", "data": data}))
    if title := " ".join(str(report.get("title") or "").split()):
        posts.append(("auto-title", {"title": title}))
    stored = True
    for route, body in posts:
        try:
            response = await wait_out_rate_limits(
                lambda route=route, body=body: client.post(
                    f"/v1/sessions/{session_id}/{route}", json=body, timeout=_POST_TIMEOUT_S
                ),
                budget_s=_POST_TIMEOUT_S,
            )
            response.raise_for_status()
        except httpx.HTTPError as exc:
            stored = False
            _logger.warning("session report not stored (session=%s): %s", session_id, exc)
    return stored
