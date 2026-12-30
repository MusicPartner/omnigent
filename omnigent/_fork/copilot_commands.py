"""``/compact``, ``/clear`` and ``/rewind`` of the web chat for GitHub Copilot's three forms."""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from fastapi.responses import JSONResponse, Response

from omnigent.harness_aliases import canonicalize_harness
from omnigent.native._native_supersession import supersession_notice_text

logger = logging.getLogger(__name__)

COMPACT = "/compact"
NOTHING_TO_COMPACT = (
    "There is nothing to compact now: GitHub Copilot reads this chat again with your next "
    "message. Send a message first, then compact."
)

# Harnesses whose new client reads the chat's history from Omnigent, so a new session with less
# of that history is all that ``/clear`` and ``/rewind`` need. ``acp`` is every ACP agent.
_READS_THE_CHAT = frozenset({"claude-sdk", "copilot", "acp"})


def reads_the_chat(harness: str | None) -> bool:
    """Whether a session on *harness* can continue in a new one with less history."""
    return canonicalize_harness(harness) in _READS_THE_CHAT


def clears_into_new_session(harness: str | None) -> bool:
    """Whether ``/clear`` continues a session on *harness* in a new one that the server makes."""
    return reads_the_chat(harness) or canonicalize_harness(harness) == "copilot-native"


def recording_to_resume(release_body: str) -> str | None:
    """The recording that the new session resumes, from the runner's answer to ``clear``.

    Empty when Copilot's terminal went on to a conversation without a message.
    """
    recording = json.loads(release_body).get("external_session_id") if release_body else None
    return recording if isinstance(recording, str) else None


def left_in_terminal_notice(new_session_id: str) -> str:
    """The last words of a chat whose terminal went on to another conversation."""
    return supersession_notice_text(
        new_session_id,
        outcome="This conversation was ended in the terminal, by `/new`, `/clear` or `/resume`.",
    )


async def compact_terminal(session_id: str) -> Response:
    """Type ``/compact`` into Copilot's terminal; its event log reports the start and the end."""
    from omnigent.harnesses.copilot_native import bridge
    from omnigent.runner.app_support import _client_safe_error_detail

    # ``opens_turn`` comes from the patch in ``copilot_native_pane``.
    inject: Any = bridge.inject_user_message
    bridge_dir = bridge.bridge_dir_for_session_id(session_id)
    try:
        await asyncio.to_thread(inject, bridge_dir, content=COMPACT, opens_turn=False)
    except (RuntimeError, OSError) as exc:
        return JSONResponse(
            status_code=503,
            content={
                "error": "copilot_native_compact_failed",
                "detail": _client_safe_error_detail(exc, context="copilot-native compact"),
            },
        )
    return Response(status_code=200)


def is_compact(text: str) -> bool:
    """Whether a turn's text is the command that the runner sends for ``/compact``."""
    return text.strip() == COMPACT


async def compact_sdk_session(session: Any, timeout_s: float) -> None:  # type: ignore[explicit-any]
    """Compact an SDK session; its ``SESSION_COMPACTION_COMPLETE`` event carries the summary.

    A failure leaves the session as it was. The runner reports it, as no summary comes.
    """
    try:
        await session.rpc.history.compact(timeout=timeout_s)
    except Exception:
        logger.warning("GitHub Copilot did not compact the session", exc_info=True)
