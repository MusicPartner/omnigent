"""Notes for the person about what a terminal session started without.

Upstream stores a note as an ``error`` item of level ``info``. The page draws it neutral, but
whoever looks for the outcome of a message finds an error. So no note is stored before the
person's own message is through, and each one only once per session.
"""

from __future__ import annotations

import functools
import logging
import urllib.parse
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from omnigent._fork.patches import Patch, register

if TYPE_CHECKING:
    import asyncio

    import httpx

_logger = logging.getLogger(__name__)
_MAX_SOURCE_ID = 256
# Short: the chat's own messages wait behind a note.
_RETRY_BUDGET_S = 5.0


@dataclass
class _Held:
    posts: dict[str, Callable[[], Awaitable[None]]] = field(default_factory=dict)
    turn_seen: bool = False


# The notes of sessions whose first turn since their start has not ended.
_held: dict[str, _Held] = {}
_posting: set[asyncio.Task[None]] = set()


async def post_note(
    client: httpx.AsyncClient | None, session_id: str, *, code: str, note: str, about: str = ""
) -> None:
    """Store *note* in the session, unless it has the note of this *code* and *about* already."""
    import httpx

    from omnigent.util.http_retry import wait_out_rate_limits

    if client is None:
        return
    item = {"source": "execution", "code": code, "message": note, "level": "info"}
    # The server derives the item's id from the source id, and keeps the first.
    source_id = f"note:{code}:{about}"[:_MAX_SOURCE_ID]
    data = {"item_type": "error", "item_data": item, "source_id": source_id}
    try:
        response = await wait_out_rate_limits(
            lambda: client.post(
                f"/v1/sessions/{urllib.parse.quote(session_id, safe='')}/events",
                json={"type": "external_conversation_item", "data": data},
                timeout=30.0,
            ),
            budget_s=_RETRY_BUDGET_S,
        )
        response.raise_for_status()
    except (httpx.HTTPError, RuntimeError):  # a closed client only loses the note
        _logger.warning("could not store the note %s of session %s", code, session_id)


def hold(session_id: str, key: str, post: Callable[[], Awaitable[None]]) -> None:
    """Run *post* when the session's next turn has ended, once for each *key*."""
    _held.setdefault(session_id, _Held()).posts[key] = post


def _start(post: Coroutine[Any, Any, None]) -> None:
    import asyncio

    task = asyncio.get_running_loop().create_task(post)
    _posting.add(task)
    task.add_done_callback(_posting.discard)


def after_this_turn(post: Callable[[], Coroutine[Any, Any, None]]) -> None:
    """Run *post* when the task of the turn that calls this has ended."""
    import asyncio

    if (this_turn := asyncio.current_task()) is not None:
        this_turn.add_done_callback(lambda _turn: _start(post()))


def _after_a_turn(original: Callable[..., None], _module: Any) -> Callable[..., None]:
    async def post(held: _Held) -> None:
        for send in held.posts.values():
            await send()

    @functools.wraps(original)
    def note_external_session_status(self: Any, session_id: str, status: str) -> None:
        original(self, session_id, status)
        held = _held.get(session_id)
        if held is None:
            return
        if status == "running":
            held.turn_seen = True
        elif status == "idle" and held.turn_seen:
            del _held[session_id]
            _start(post(held))

    return note_external_session_status


register(
    Patch(
        "omnigent.runner.resource_registry",
        "SessionResourceRegistry.note_external_session_status",
        _after_a_turn,
        "58edc93d9aa1a53e",
        "store the notes about a session's start once its first turn has ended",
    )
)
