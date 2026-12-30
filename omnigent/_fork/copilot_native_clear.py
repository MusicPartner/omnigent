"""Native Copilot: ``/clear`` continues in a new session, from the web and from the terminal.

A terminal's policy hook, tool relay and bridge folder belong to one session. So the terminal is
not handed over: it ends, and the new session starts its own. After ``/clear``, ``/new`` or
``/resume`` in the terminal Copilot writes another recording, which the new session resumes.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fastapi.responses import JSONResponse, Response

if TYPE_CHECKING:
    import httpx

    from omnigent._fork.copilot_native_status import _Session

_logger = logging.getLogger(__name__)

_LOOK_S = 0.5
_RETRY_S = 5.0
# A refusal can be a turn that just began; so many in a row are the server's answer.
_REFUSALS = 3


def _busy(detail: str) -> Response:
    return JSONResponse(
        status_code=409, content={"error": "copilot_native_busy", "detail": detail}
    )


async def end_idle_terminal(session_id: str) -> Response | None:
    """End the session's terminal; return a refusal while a turn runs."""
    from omnigent._fork.copilot_native_hook_watch import _terminals
    from omnigent._fork.copilot_native_status import _sessions
    from omnigent.harnesses.copilot_native import bridge

    session = _sessions.get(session_id)
    if session is not None and session.works():
        return _busy("A turn is running; stop it first.")
    bridge_dir = bridge.bridge_dir_for_session_id(session_id)
    terminal = _terminals.get(bridge_dir)
    if terminal is not None and terminal.running():
        await asyncio.to_thread(_continues_in, bridge_dir, "")
        await terminal.end()
    return None


async def release_terminal(session_id: str) -> Response:
    """End the terminal of a session that continues in a new one, unless a turn runs.

    When Copilot left the session's own recording, the answer names the one that the new session
    resumes, empty before its first message. Only that session may then open it.
    """
    from omnigent._fork.copilot_import import release_recording
    from omnigent._fork.copilot_native_status import _sessions

    session = _sessions.get(session_id)
    recording = session.elsewhere() if session is not None else None
    # What a person typed since ``continue_elsewhere`` looked would be lost; it tries again.
    if session is not None and session.leaving:
        if not await asyncio.to_thread(_can_leave, session):
            return _busy("A person types in GitHub Copilot's terminal.")
    if refusal := await end_idle_terminal(session_id):
        return refusal
    if recording is None:
        return Response(status_code=200)
    name = ""
    if await asyncio.to_thread((recording / "events.jsonl").exists):
        name = recording.name
        if not await asyncio.to_thread(release_recording, name, session_id):
            return Response(status_code=200)
    return JSONResponse({"external_session_id": name})


async def name_new_chat(source_id: str, session_id: str) -> Response:
    """Let the command line that showed the ended terminal of *source_id* open *session_id*.

    That is the same chat after a change that takes a new start.
    """
    from omnigent.harnesses.copilot_native import bridge

    bridge_dir = bridge.bridge_dir_for_session_id(source_id)
    await asyncio.to_thread(_continues_in, bridge_dir, session_id)
    return Response(status_code=200)


def _continues_in(bridge_dir: Path, session_id: str) -> None:
    """Write the new chat's id, empty while it is not known."""
    from omnigent._fork.copilot_native_hook_watch import CONTINUED_FILE

    # Without a terminal there is no folder, and nobody to tell.
    with contextlib.suppress(OSError):
        (bridge_dir / CONTINUED_FILE).write_text(session_id, encoding="utf-8")


def _can_leave(session: _Session) -> bool:
    """Whether the terminal rests and shows an input line without text.

    A page such as /help covers the line, and what a person typed there.
    """
    from omnigent._fork.copilot_native_pane import _composer
    from omnigent._fork.copilot_native_status import _rests
    from omnigent.harnesses.copilot_native import bridge

    if session.log is None or _rests(session) is None:
        return False
    composer = _composer(bridge.capture_copilot_pane(session.log[1]) or "")
    return composer is not None and composer.text == ""


async def continue_elsewhere(
    module: Any,
    connection: Mapping[str, Any],
    session: _Session,
    tell: Callable[[str], Awaitable[None]],
) -> None:
    """Continue the chat in a new session once Copilot rests in another recording.

    :param module: The forwarder.
    :param connection: What the mirror was started with.
    :param tell: Shows a person why the chat stays behind.
    """
    from omnigent._fork.copilot_import import belongs_to_a_chat
    from omnigent._fork.copilot_native_hook_watch import CONTINUED_FILE
    from omnigent._fork.held_posts import held_s, is_limited
    from omnigent.cli_auth import open_server_client

    seen: Path | None = None
    refused: Path | None = None
    refusals = 0
    wait_s = _LOOK_S
    while True:
        await asyncio.sleep(max(wait_s, held_s()))
        wait_s = _LOOK_S
        try:
            before, seen = seen, session.elsewhere()
            if seen != before:
                refusals, refused = 0, None
            # The second look: Copilot may only be on its way from one recording to the other.
            if seen is None or seen == refused or seen != before or session.works():
                continue
            if not session.has_terminal() or not await asyncio.to_thread(_can_leave, session):
                continue
            if await asyncio.to_thread(belongs_to_a_chat, seen.name):
                refused = seen
                await tell(
                    "GitHub Copilot opened a conversation in its terminal that belongs to another "
                    "chat, so this chat does not show it. Continue in that chat."
                )
                continue
            wait_s = _RETRY_S
            session.leaving = True
            async with open_server_client(
                connection["base_url"],
                headers=connection["headers"],
                auth=connection.get("auth"),
                timeout=module._POST_TIMEOUT_S,
            ) as client:
                answer = await client.post(
                    f"/v1/sessions/{connection['session_id']}/events",
                    json={"type": "clear", "data": {}},
                )
            if answer.is_success:
                return
            if session.log is not None:  # nobody need wait for the new chat
                (session.log[1] / CONTINUED_FILE).unlink(missing_ok=True)
            if is_limited(answer):
                continue
            refusals += answer.is_client_error
            if refusals >= _REFUSALS:
                refused = seen
                await tell(
                    "GitHub Copilot began another conversation in its terminal, and this chat "
                    f"does not show it: {_reason(answer)}"
                )
        except Exception:
            _logger.warning("copilot-native: could not follow a new conversation", exc_info=True)
        finally:
            session.leaving = False


def _reason(answer: httpx.Response) -> str:
    try:
        return str(answer.json()["error"]["message"])
    except (KeyError, TypeError, ValueError):
        return f"the server answered {answer.status_code}."
