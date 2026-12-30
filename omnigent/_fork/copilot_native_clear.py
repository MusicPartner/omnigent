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

# Recordings that a session continues whose chat has nothing of them yet.
_unposted: set[Path] = set()


def take_unposted(events_file: Path) -> bool:
    """Whether the mirror that starts now must post all of *events_file*, asked once."""
    if events_file not in _unposted:
        return False
    _unposted.remove(events_file)
    return True


async def end_idle_terminal(session_id: str) -> Response | None:
    """End the session's terminal; return a refusal while a turn runs."""
    from omnigent._fork.copilot_native_hook_watch import _terminals
    from omnigent._fork.copilot_native_status import _sessions
    from omnigent.harnesses.copilot_native import bridge

    session = _sessions.get(session_id)
    if session is not None and session.works():
        return JSONResponse(
            status_code=409,
            content={
                "error": "copilot_native_busy",
                "detail": "A turn is running; stop it first.",
            },
        )
    bridge_dir = bridge.bridge_dir_for_session_id(session_id)
    terminal = _terminals.get(bridge_dir)
    if terminal is not None and terminal.running():
        await asyncio.to_thread(_continues_in, bridge_dir, "")
        await terminal.end()
    return None


async def release_terminal(session_id: str) -> Response:
    """End the terminal of a session that continues in a new one, unless a turn runs.

    The answer names the recording that the new session resumes, when Copilot left the
    session's own and has written a message since.
    """
    from omnigent._fork.copilot_native_status import _sessions

    session = _sessions.get(session_id)
    recording = session.elsewhere() if session is not None else None
    if refusal := await end_idle_terminal(session_id):
        return refusal
    events_file = recording / "events.jsonl" if recording is not None else None
    if events_file is None or not await asyncio.to_thread(events_file.exists):
        return Response(status_code=200)
    _unposted.add(events_file)
    return JSONResponse({"external_session_id": events_file.parent.name})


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
    from omnigent._fork.copilot_native_hook_watch import CONTINUED_FILE
    from omnigent.cli_auth import open_server_client

    seen: Path | None = None
    refused: Path | None = None
    refusals = 0
    wait_s = _LOOK_S
    while True:
        await asyncio.sleep(wait_s)
        wait_s = _LOOK_S
        try:
            before, seen = seen, session.elsewhere()
            if seen != before:
                refusals, refused = 0, None
            # The second look: Copilot may only be on its way from one recording to the other.
            if seen in (None, refused) or seen != before or session.works():
                continue
            if not session.has_terminal() or not await asyncio.to_thread(_can_leave, session):
                continue
            wait_s = _RETRY_S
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
            refusals += answer.is_client_error
            if refusals >= _REFUSALS:
                refused = seen
                await tell(
                    "GitHub Copilot began another conversation in its terminal, and this chat "
                    f"does not show it: {_reason(answer)}"
                )
        except Exception:
            _logger.warning("copilot-native: could not follow a new conversation", exc_info=True)


def _reason(answer: httpx.Response) -> str:
    try:
        return str(answer.json()["error"]["message"])
    except (KeyError, TypeError, ValueError):
        return f"the server answered {answer.status_code}."
