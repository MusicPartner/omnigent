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
# On a low screen the entries push that line off the top, and Copilot's status line off the
# bottom. Between them are the folder and the composer; the lowest screens show fewer entries.
_ENTRIES = re.compile(r"((?:^ └ .*\n)+).*\n╻▄.*(?:\n┃.*)+(?:\n╹▀.*)?\Z", re.MULTILINE)
_MORE_ENTRIES = re.compile(r" └ (\d+) More Items")
# Its key hints are at the bottom, so they are there in the lowest terminal too.
_LIST = re.compile(r"·[\s│┃]+space[\s│┃]+grab[\s│┃]+·")
_ITEMS = re.compile(r"(\d+) items? queued")
_POLL_S = 0.1
# A look at the screen starts a program, so without news they are this far apart.
_LOOK_S = 1.0
# A message has left the queue when the screen shows a shorter one for so long.
_GONE_S = 1.5
_RECEIPT_WAIT_S = 5.0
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
    :param receipt: Start watching for the given prompt to be recorded.
    :param idle: Whether the pane shows a composer that is not in a turn.
    """

    look: Callable[[], str]
    press: Callable[..., None]
    typed: Callable[[str], str | None]
    shows_the_list: Callable[[str], bool]
    typing: threading.RLock
    receipt: Callable[[str], Callable[[], bool]]
    idle: Callable[[str], bool]


@dataclass
class _Sender:
    """Sends the queued messages of one session, in their order."""

    bridge_dir: Path
    terminal: Terminal
    # From the head: prompt text for entries we can promote, None for the rest.
    ours: list[str | None] = field(default_factory=list, init=False)
    calls_seen: float = field(default=0.0, init=False)
    pending: Callable[[], bool] | None = field(default=None, init=False)

    def add(self, waiting: int, content: str) -> None:
        """Note a message that was just queued behind *waiting* others."""
        del self.ours[waiting:]
        self.ours += [None] * (waiting - len(self.ours)) + [content]

    def run(self) -> None:
        try:
            with announced(self.bridge_dir, MESSAGE_WAITS) as renew:
                self._until_none_is_left(renew)
        except Exception:  # the messages stay in Copilot's queue, for the end of the turn
            _logger.exception("could not send a queued message into the turn")
        finally:
            with _starting:
                if _senders.get(self.bridge_dir) is self:
                    del _senders[self.bridge_dir]

    def _until_none_is_left(self, renew: Callable[[], None]) -> None:
        as_known_at = time.monotonic()
        composer_since: float | None = None
        empty_since: float | None = None
        draining = False
        unread = 0
        while unread < _UNREAD:
            pane = self.terminal.look()
            unread = 0 if pane.strip() else unread + 1
            text = self.terminal.typed(pane)
            now = time.monotonic()
            queued = queued_messages(pane)
            deadline = None
            if self.pending is not None:
                deadline = as_known_at + _RECEIPT_WAIT_S
                if now >= deadline:
                    # Another promotion could overwrite the unacknowledged prompt.
                    self.pending = None
                    draining = True
                    deadline = None
                elif self.pending():
                    self.pending = None
                    empty_since = None
            if draining or self.pending is not None:
                if not queued and self.terminal.idle(pane):
                    empty_since = now if empty_since is None else empty_since
                    if now - empty_since >= _GONE_S:
                        with self.terminal.typing, _starting:
                            current = self.terminal.look()
                            if self.terminal.idle(current) and not queued_messages(current):
                                del _senders[self.bridge_dir]
                                return
                else:
                    empty_since = None
                self._sleep_until_news(deadline)
                continue
            if text is None:
                composer_since = None
                renew()
            else:
                composer_since = composer_since or now
                with _starting:
                    if queued >= len(self.ours):
                        as_known_at = now
                        self.ours += [None] * (queued - len(self.ours))
                    elif now - as_known_at > _GONE_S:
                        # Copilot sent the first ones by itself, or a Stop dropped them all.
                        del self.ours[: len(self.ours) - queued]
                    if not any(self.ours):
                        del _senders[self.bridge_dir]
                        return
                if self._can_send(pane):
                    renew()
                    if self._send(now - composer_since):
                        composer_since, as_known_at = None, time.monotonic()
                        continue
            self._sleep_until_news()

    def _sleep_until_news(self, deadline: float | None = None) -> None:
        end = time.monotonic() + _LOOK_S
        if deadline is not None:
            end = min(end, deadline)
        while (remaining := end - time.monotonic()) > 0:
            changed = last_change(self.bridge_dir)
            if changed != self.calls_seen:
                self.calls_seen = changed
                return
            time.sleep(min(_POLL_S, remaining))

    def _can_send(self, pane: str) -> bool:
        """Return whether a message is at the head of the queue, and no draft would go along."""
        return (
            bool(self.ours and self.ours[0] is not None)
            and queued_messages(pane) == len(self.ours)
            and self.terminal.typed(pane) == ""
        )

    def _send(self, composer_for_s: float) -> bool:
        """Send the messages when no question can come; return whether the list was opened."""
        if not no_question_can_come(self.bridge_dir, composer_for_s):
            return False
        with self.terminal.typing, announced(self.bridge_dir, LIST_IS_OPEN) as renew:
            # Again, now that the relay holds every answer that a question could follow.
            if not self._can_send(self.terminal.look()) or not no_question_can_come(
                self.bridge_dir, composer_for_s
            ):
                return False
            content = self.ours[0]
            assert content is not None
            receipt = self.terminal.receipt(content)
            left = self._through_the_list(renew)
            with _starting:
                removed = len(self.ours) - left if left >= 0 else 0
                if removed > 0:
                    del self.ours[:removed]
                    # Copilot can replace a promoted prompt until it records the input.
                    self.pending = receipt
                else:
                    # Leave the blocked batch for Copilot to drain normally.
                    blocked = [*self.ours, None].index(None)
                    self.ours[:blocked] = [None] * blocked
            return True

    def _through_the_list(self, renew: Callable[[], None]) -> int:
        """Promote at most the head of the queue and return the observed remaining count."""
        terminal = self.terminal
        opened = False
        tries = 0
        # A second Escape at the composer would stop the turn, so a slow screen gets its time.
        next_key = 0.0
        unread = 0
        while unread < _UNREAD and tries <= 2 * _TRIES:
            pane = terminal.look()
            unread = 0 if pane.strip() else unread + 1
            text = terminal.typed(pane)
            shows_the_list = text is None and terminal.shows_the_list(pane)
            if text is not None or shows_the_list:
                renew()
            ready = time.monotonic() >= next_key
            if text is not None:
                if opened or text or not queued_messages(pane) or (ready and tries == _TRIES):
                    return queued_messages(pane)
                if ready:
                    terminal.press("C-q")
                    tries += 1
                    next_key = time.monotonic() + _SCREEN_S
            elif shows_the_list:
                if not opened:
                    opened, tries = True, 0
                    found = _ITEMS.search(pane)
                    if not found or int(found[1]) == len(self.ours):
                        terminal.press("s", "Escape")
                    else:
                        terminal.press("Escape")
                    next_key = time.monotonic() + _SCREEN_S
                elif ready:
                    terminal.press("Escape")
                    tries += 1
                    next_key = time.monotonic() + _SCREEN_S
            time.sleep(_POLL_S / 2)
        return -1


def queued_messages(pane: str) -> int:
    """Return how many messages *pane* shows as waiting for the turn to end."""
    if found := _QUEUED.findall(pane):
        return int(found[-1])
    entries = _ENTRIES.search(pane.rstrip())
    if entries is None:
        return 0
    more = map(_MORE_ENTRIES.match, entries[1].splitlines())
    return sum(int(line[1]) if line else 1 for line in more)


_starting = threading.Lock()
_senders: dict[Path, _Sender] = {}


def send_into_turn(bridge_dir: Path, terminal: Terminal, before: str, content: str) -> None:
    """Send the message just queued into the running turn, as soon as no question can come.

    :param before: The screen from before it was queued.
    """
    with _starting:
        if sender := _senders.get(bridge_dir):
            sender.add(queued_messages(before), content)
            return
        sender = _senders[bridge_dir] = _Sender(bridge_dir, terminal)
        sender.add(queued_messages(before), content)
    threading.Thread(target=sender.run, daemon=True, name="copilot-queue").start()
