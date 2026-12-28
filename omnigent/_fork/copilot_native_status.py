"""Native Copilot: a session runs from a message until Copilot's log ends the turn.

The mirror reads both ends of a turn in the log. Two other places in the runner report the same
session without it: the end of a message's delivery says idle, and the watcher of the terminal
says running at every change of the screen, which on the server also clears the error of a failed
turn. So neither is heard where it contradicts the log. What was held back that way and the log
never makes good, as after a command that starts no turn, comes once the terminal rests.
"""

from __future__ import annotations

import contextlib
import functools
import logging
import secrets
import time
from collections.abc import AsyncIterator, Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from omnigent._fork.copilot_native_state import _ends, _given_up, _open_turns
from omnigent._fork.patches import Patch, register

_logger = logging.getLogger(__name__)

_LOOK_S = 0.5
# How long the screen and the log must show no work before a session is idle without its log.
_REST_S = 3.0


@dataclass
class _Session:
    """What the runner knows of a session's work.

    :param log: Copilot's log and the bridge folder while a mirror follows the session.
    :param began: When the runner last began to deliver a message.
    :param over: When its work last ended without the log saying so.
    :param owed_at: When an idle was last held back.
    """

    log: tuple[Path, Path] | None = None
    began: float = 0.0
    over: float = 0.0
    owed_at: float = 0.0

    def turn(self) -> str:
        """Return the turn that is open in the log, ``""`` without one."""
        return _open_turns.get(self.log[0], "") if self.log else ""

    def ended_at(self) -> float:
        return max(self.over, _ends.get(self.log[0], 0.0) if self.log else 0.0)

    def works(self) -> bool:
        return bool(self.turn()) or self.began > self.ended_at()

    def has_terminal(self) -> bool:
        from omnigent._fork.copilot_native_hook_watch import _terminals

        terminal = _terminals.get(self.log[1]) if self.log else None
        return terminal is None or terminal.running()


_sessions: dict[str, _Session] = {}


def _session(session_id: str) -> _Session:
    return _sessions.setdefault(session_id, _Session())


def _note_message(original: Callable[..., None], _module: Any) -> Callable[..., None]:
    @functools.wraps(original)
    def wake(self: Any, session_id: str) -> None:
        # The runner calls this only where it reports that a message's turn runs.
        _session(session_id).began = time.monotonic()
        original(self, session_id)

    return wake


def _follow_the_log(original: Callable[..., bool], module: Any) -> Callable[..., bool]:
    from omnigent.entities.session_resources import terminal_resource_id

    terminal = terminal_resource_id("copilot", "main")

    @functools.wraps(original)
    def claim(self: Any, session_id: str, status: str, *args: Any, **kwargs: Any) -> bool:
        role = self.terminal_resource_role(session_id, terminal)
        if role == module.COPILOT_NATIVE_TERMINAL_ROLE and status in ("running", "idle"):
            session = _session(session_id)
            if session.works() is not (status == "running"):
                if session.turn():
                    session.owed_at = time.monotonic()
                return False
        return original(self, session_id, status, *args, **kwargs)

    return claim


def _hold_what_the_log_denies(original: Callable[..., None], _module: Any) -> Callable[..., None]:
    @functools.wraps(original)
    def put(queue: Any, item: Any, **options: Any) -> None:
        session = _sessions.get(options.get("session_id") or "")
        if session and isinstance(item, dict) and item.get("type") == "session.status":
            status = item.get("status")
            if session.log and session.has_terminal():
                if status == "running" and not session.works():
                    item["status"] = "idle"  # the runner notes for itself what stands here
                    return
                if status in ("idle", "waiting") and session.works():
                    session.owed_at = time.monotonic()
                    item["status"] = "running"
                    return
            if status in ("idle", "failed"):
                session.over = time.monotonic()
        original(queue, item, **options)

    return put


def _rests(session: _Session) -> int | None:
    """Return how long the log is when the screen shows no work, ``None`` when it may."""
    from omnigent._fork.copilot_native_pane import _composer, _question_open, _turn_open
    from omnigent._fork.copilot_native_review import _log_end
    from omnigent.harnesses.copilot_native import bridge

    assert session.log is not None
    events_file, bridge_dir = session.log
    pane = bridge.capture_copilot_pane(bridge_dir) or ""
    if not pane.strip() or _turn_open(pane) or _question_open(pane, bridge):
        return None
    composer = _composer(pane)
    if session.turn() and not (composer and composer.status):
        return None  # a low terminal does not show whether the turn goes on
    return _log_end(events_file)


async def _settle(session: _Session, post: Callable[[str, str], Any]) -> None:
    """Post the idle that is owed, once the terminal rests."""
    import asyncio

    rested: int | None = None
    since = 0.0
    while True:
        await asyncio.sleep(_LOOK_S)
        if session.owed_at <= session.ended_at():
            rested = None
            continue
        try:
            now, length = time.monotonic(), await asyncio.to_thread(_rests, session)
            if length is None or length != rested:
                rested, since = length, now
                continue
            if now - since < _REST_S:
                continue
            turn = session.turn()
            await post("idle", turn or f"copilot:{secrets.token_hex(16)}")
            session.over = time.monotonic()
            if turn:
                _given_up.add(turn)
            opened = session.turn()
            if opened and opened != turn:
                await post("running", opened)  # it began while the idle was on its way
        except Exception:
            _logger.warning("copilot-native: could not end a session's work", exc_info=True)


@contextlib.asynccontextmanager
async def followed(
    module: Any, connection: Mapping[str, Any], bridge_dir: Path, events_file: Path
) -> AsyncIterator[None]:
    """Let the log of a session decide on its status, for as long as a mirror reads it.

    :param module: The forwarder.
    :param connection: What the mirror was started with.
    """
    import asyncio

    from omnigent.cli_auth import open_server_client

    async def post(status: str, response_id: str) -> None:
        async with open_server_client(
            connection["base_url"],
            headers=connection["headers"],
            auth=connection.get("auth"),
            timeout=module._POST_TIMEOUT_S,
        ) as client:
            await module._post_external_session_status(
                client,
                session_id=connection["session_id"],
                terminal=module._TerminalStatus("", status, None, response_id),
            )

    session = _session(connection["session_id"])
    log = session.log = (events_file, bridge_dir)
    settle = asyncio.create_task(_settle(session, post))
    try:
        yield
    finally:
        settle.cancel()
        if session.log is log:
            session.log = None


register(
    Patch(
        "omnigent.runner.resource_registry",
        "SessionResourceRegistry.wake_session_terminal_watchers",
        _note_message,
        "ea7cfca9e0ee9373",
        "know from when on a message is on its way to Copilot",
    )
)
register(
    Patch(
        "omnigent.runner.resource_registry",
        "SessionResourceRegistry._claim_status_edge",
        _follow_the_log,
        "c9bec6d93c5534b2",
        "a change on Copilot's screen neither clears a turn's error nor ends a turn",
    )
)
register(
    Patch(
        "omnigent.runner.app",
        "bounded_put",
        _hold_what_the_log_denies,
        "1c4bb7658448dcdb",
        "a Copilot turn goes on when the delivery of its message has ended",
    )
)
