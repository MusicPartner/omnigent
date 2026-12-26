"""Hand a message that waits in Copilot's queue to the running turn, without Enter.

A question can open at any moment and takes Enter as its "yes". No question takes Ctrl+Q, which
queues the message until the turn ends, nor the "s" of Copilot's own list of queued messages,
which sends it into the turn. Only Escape closes that list, and a question would take it as
"no". So the list opens only while no question can come. Until then the message is in Copilot's
queue, where Stop drops it and the end of the turn sends it.
"""

from __future__ import annotations

import logging
import os
import re
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from omnigent._fork.copilot_native_open_calls import (
    LIST_IS_OPEN,
    MESSAGE_WAITS,
    announced,
    last_change,
    no_calls_yet,
    no_question_can_come,
)

_logger = logging.getLogger(__name__)

# Copilot has the list only with this switch. Without it a message stays queued.
_SWITCHES = "COPILOT_CLI_ENABLED_FEATURE_FLAGS"
_LIST_SWITCH = "QUEUE_MANAGER"
_QUEUED = re.compile(r"(?:^|[│┃])\s*Queued \((\d+)\) ctrl\+", re.MULTILINE)
# Its key hints are at the bottom, so they are there in the lowest terminal too.
_LIST = re.compile(r"·[\s│┃]+space[\s│┃]+grab[\s│┃]+·")
_ITEMS = re.compile(r"(\d+) items? queued")
_POLL_S = 0.1
# A look at the screen starts a program, so without news they are this far apart.
_LOOK_S = 1.0
# The queue is gone when the screen shows none for so long.
_GONE_S = 1.5
# How long a slow screen may still show what a key has changed.
_SCREEN_S = 1.5
_TRIES = 3
_UNREAD = 20


def queue_env(bridge_dir: Path, env: Mapping[str, str]) -> dict[str, str]:
    """Prepare a launch; return the switch for the list, with those already in *env*."""
    no_calls_yet(bridge_dir)
    switches = env.get(_SWITCHES, os.environ.get(_SWITCHES, ""))
    return {_SWITCHES: f"{switches},{_LIST_SWITCH}" if switches else _LIST_SWITCH}


def list_is_open(pane: str) -> bool:
    """Return whether *pane* shows the list; a question can quote these words."""
    return _LIST.search(pane) is not None


@dataclass(frozen=True)
class Terminal:
    """What the sender needs of one Copilot terminal.

    :param look: Returns the screen.
    :param press: Sends keys in one call.
    :param typed: Returns what the composer of a screen holds, ``None`` without a composer.
    :param shows_the_list: Whether the list, and no question, holds a screen.
    :param typing: Held while anything types into it.
    """

    look: Callable[[], str]
    press: Callable[..., None]
    typed: Callable[[str], str | None]
    shows_the_list: Callable[[str], bool]
    typing: threading.RLock


@dataclass
class _Sender:
    """Sends the queued messages of one session, in their order."""

    bridge_dir: Path
    terminal: Terminal
    messages: int = 1
    calls_seen: float = field(default=0.0, init=False)

    def run(self) -> None:
        try:
            with announced(self.bridge_dir, MESSAGE_WAITS) as renew:
                self._until_the_queue_is_empty(renew)
        except Exception:  # the messages stay in Copilot's queue, for the end of the turn
            _logger.exception("could not send a queued message into the turn")
        finally:
            with _starting:
                if _senders.get(self.bridge_dir) is self:
                    del _senders[self.bridge_dir]

    def _until_the_queue_is_empty(self, renew: Callable[[], None]) -> None:
        seen_at = time.monotonic()
        composer_since: float | None = None
        known = self.messages
        unread = 0
        while unread < _UNREAD:
            pane = self.terminal.look()
            unread = 0 if pane.strip() else unread + 1
            text = self.terminal.typed(pane)
            now = time.monotonic()
            if text is None:
                composer_since = None
                renew()
            else:
                composer_since = composer_since or now
                queued = _queued(pane)
                if queued:
                    seen_at = now
                elif now - seen_at > _GONE_S:
                    with _starting:
                        if self.messages == known:
                            del _senders[self.bridge_dir]
                            return
                    # Another one was queued just now.
                    known, seen_at = self.messages, now
                # A person's draft would go along, and their own queued message is not ours.
                if text == "" and 0 < queued <= self.messages:
                    renew()
                    if self._send(now - composer_since):
                        composer_since = None
                        known = self.messages
                        continue
            self._sleep_until_news()

    def _sleep_until_news(self) -> None:
        end = time.monotonic() + _LOOK_S
        while time.monotonic() < end:
            changed = last_change(self.bridge_dir)
            if changed != self.calls_seen:
                self.calls_seen = changed
                return
            time.sleep(_POLL_S)

    def _send(self, composer_for_s: float) -> bool:
        """Send the messages when no question can come; return whether the list was opened."""
        if not no_question_can_come(self.bridge_dir, composer_for_s):
            return False
        with self.terminal.typing, announced(self.bridge_dir, LIST_IS_OPEN) as renew:
            # Again, now that the relay holds every answer that a question could follow.
            pane = self.terminal.look()
            queued = _queued(pane)
            if (
                self.terminal.typed(pane) != ""
                or not 0 < queued <= self.messages
                or not no_question_can_come(self.bridge_dir, composer_for_s)
            ):
                return False
            self._through_the_list(renew)
            with _starting:
                self.messages -= queued
            return True

    def _through_the_list(self, renew: Callable[[], None]) -> None:
        """Open the list, send what it holds and close it."""
        terminal = self.terminal
        opened = closed = False
        tries = 0
        items = -1
        # A second Escape at the composer would stop the turn, so a slow screen gets its time.
        next_key = 0.0
        unread = 0
        while unread < _UNREAD:
            pane = terminal.look()
            unread = 0 if pane.strip() else unread + 1
            text = terminal.typed(pane)
            shows_the_list = text is None and terminal.shows_the_list(pane)
            if text is not None or shows_the_list:
                renew()
            ready = time.monotonic() >= next_key
            if text is not None:
                if closed or text or not _queued(pane) or (ready and tries == _TRIES):
                    return
                if ready and not opened:
                    terminal.press("C-q")
                    tries += 1
                    next_key = time.monotonic() + _SCREEN_S
            elif shows_the_list:
                opened = True
                found = _ITEMS.search(pane)
                left = int(found[1]) if found else 0
                if ready or (left != items and not closed):
                    items = left
                    closed = left <= 1
                    terminal.press(*(("s", "Escape") if closed else ("s",)))
                    next_key = time.monotonic() + _SCREEN_S
            time.sleep(_POLL_S / 2)


def _queued(pane: str) -> int:
    found = _QUEUED.findall(pane)
    return int(found[-1]) if found else 0


_starting = threading.Lock()
_senders: dict[Path, _Sender] = {}


def send_into_turn(bridge_dir: Path, terminal: Terminal) -> None:
    """Send the message just queued into the running turn, as soon as no question can come."""
    with _starting:
        if sender := _senders.get(bridge_dir):
            sender.messages += 1
            return
        sender = _senders[bridge_dir] = _Sender(bridge_dir, terminal)
    threading.Thread(target=sender.run, daemon=True, name="copilot-queue").start()
