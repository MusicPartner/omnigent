"""Native Copilot: a session runs from a message until Copilot's log ends the turn.

The mirror reads both ends of a turn in the log. Two other places in the runner report the same
session without it: the end of a message's delivery says idle, and the watcher of the terminal
says running at every change of the screen, which on the server also clears the error of a failed
turn. So neither is heard where it contradicts the log. What was held back that way and the log
never makes good, as after a command that starts no turn, comes once the terminal rests.

After /clear or /new Copilot writes another recording, which the mirror does not follow. Until
the chat continues in a new session (``copilot_native_clear``), the screen says when work begins
that no message of the runner brought.
"""

from __future__ import annotations

import contextlib
import functools
import logging
import math
import secrets
import time
from collections.abc import AsyncIterator, Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from omnigent._fork.copilot_native_state import _ends, _given_up, _open_turns
from omnigent._fork.patches import Patch, register

_logger = logging.getLogger(__name__)

_LOOK_S = 0.5
# The same while the screen shows work: each look starts two programs.
_WORKS_LOOK_S = 5.0
# How long after a message its mirror can begin: it may first have to start Copilot.
_LAUNCH_S = 300.0
# How long the screen and the log must show no work before a session is idle without its log.
_REST_S = 3.0


@dataclass
class _Session:
    """What the runner knows of a session's work.

    :param log: Copilot's log and the bridge folder while a mirror follows the session.
    :param began: When its work last began: as the runner began to deliver a message, or as
        ``seen``.
    :param seen: When the screen last showed work that the followed log cannot have.
    :param over: When its work last ended without the log saying so.
    :param owed_at: When an idle was last held back.
    :param given_up: The turns that ended without the log saying so.
    :param leaving: Whether the runner itself has asked to continue the chat in a new session.
    """

    log: tuple[Path, Path] | None = None
    began: float = 0.0
    seen: float = 0.0
    over: float = 0.0
    owed_at: float = 0.0
    given_up: set[str] = field(default_factory=set)
    leaving: bool = False

    def turn(self) -> str:
        """Return the turn that is open in the log, ``""`` without one."""
        return _open_turns.get(self.log[0], "") if self.log else ""

    def ended_at(self) -> float:
        return max(self.over, _ends.get(self.log[0], 0.0) if self.log else 0.0)

    def begin(self) -> None:
        """Note that work begins, after its last end even within one step of a coarse clock."""
        self.began = max(time.monotonic(), math.nextafter(self.ended_at(), math.inf))

    def owe_idle(self) -> None:
        self.owed_at = max(time.monotonic(), self.began)

    def works(self) -> bool:
        return bool(self.turn()) or self.began > self.ended_at()

    def has_terminal(self) -> bool:
        from omnigent._fork.copilot_native_hook_watch import _terminals

        terminal = _terminals.get(self.log[1]) if self.log else None
        return terminal is None or terminal.running()

    def elsewhere(self) -> Path | None:
        """The recording Copilot left the followed log for: /clear and /new begin another."""
        from omnigent._fork.copilot_native_hook_watch import _watches

        watch = _watches.get(self.log[1]) if self.log else None
        if self.log is None or watch is None:
            return None
        # A lock stays behind when its Copilot ended badly, and also in the recording left with
        # /new. The mirror starts after Copilot, so a lock of this launch is newer than it.
        written = {
            lock.parent for lock in list(watch.locks.values()) if _written_since(lock, watch.began)
        }
        return None if self.log[0].parent in written else max(written, default=None)


def _written_since(lock: Path, began: float) -> bool:
    try:
        return lock.stat().st_mtime >= began
    except OSError:
        return False


# The sessions of native Copilot, and those that got a message a moment ago: before its first
# mirror runs, nothing here tells a session of Copilot from another agent's.
_sessions: dict[str, _Session] = {}


def turn_is_open(session_id: str) -> bool:
    """Whether Copilot's log shows a turn of the session that has not ended."""
    session = _sessions.get(session_id)
    return bool(session and session.turn())


def _note_message(original: Callable[..., None], _module: Any) -> Callable[..., None]:
    @functools.wraps(original)
    def wake(self: Any, session_id: str) -> None:
        # The runner calls this only where it reports that a message's turn runs.
        now = time.monotonic()
        for known, session in list(_sessions.items()):
            if session.log is None and now - session.began > _LAUNCH_S:
                _sessions.pop(known, None)
        _sessions.setdefault(session_id, _Session()).begin()
        original(self, session_id)

    return wake


def _follow_the_log(original: Callable[..., bool], module: Any) -> Callable[..., bool]:
    from omnigent.entities.session_resources import terminal_resource_id

    terminal = terminal_resource_id("copilot", "main")

    @functools.wraps(original)
    def claim(self: Any, session_id: str, status: str, *args: Any, **kwargs: Any) -> bool:
        role = self.terminal_resource_role(session_id, terminal)
        if role == module.COPILOT_NATIVE_TERMINAL_ROLE and status in ("running", "idle"):
            session = _sessions.get(session_id) or _Session()
            if session.works() is not (status == "running"):
                if status == "idle":
                    if session.turn() or session.began == session.seen:
                        session.owe_idle()
                    return False
                if session.elsewhere() is None:
                    return False
                session.begin()
                session.seen = session.began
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
                    session.owe_idle()
                    item["status"] = "running"
                    return
            if status in ("idle", "failed"):
                session.over = time.monotonic()
                if session.log is None:
                    _sessions.pop(options["session_id"], None)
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
    wait_s = _LOOK_S
    while True:
        await asyncio.sleep(wait_s)
        wait_s = _LOOK_S
        if session.owed_at <= session.ended_at():
            rested = None
            continue
        try:
            now, length = time.monotonic(), await asyncio.to_thread(_rests, session)
            if length is None or length != rested:
                rested, since = length, now
                if length is None:
                    wait_s = _WORKS_LOOK_S
                continue
            if now - since < _REST_S:
                continue
            turn = session.turn()
            await post("idle", turn or f"copilot:{secrets.token_hex(16)}")
            session.over = time.monotonic()
            if turn:
                session.given_up.add(turn)
                _given_up.add(turn)
            opened = session.turn()
            if opened and opened != turn:
                await post("running", opened)  # it began while the idle was on its way
        except Exception:
            _logger.warning("copilot-native: could not end a session's work", exc_info=True)


@contextlib.asynccontextmanager
async def followed(
    module: Any, connection: Mapping[str, Any], bridge_dir: Path, events_file: Path
) -> AsyncIterator[_Session]:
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

    session = _sessions.setdefault(connection["session_id"], _Session())
    log = session.log = (events_file, bridge_dir)
    settle = asyncio.create_task(_settle(session, post))
    try:
        yield session
    finally:
        settle.cancel()
        if session.log is log:
            session.over = session.ended_at()
            session.log = None
            _open_turns.pop(events_file, None)
            _ends.pop(events_file, None)
            _given_up.difference_update(session.given_up)
            session.given_up.clear()
            # A message on its way outlives a mirror that starts again.
            if session.began <= session.over:
                _sessions.pop(connection["session_id"], None)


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
        "63b4ae3e5a681402",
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
