"""Answers for the two questions native Copilot asks only on its screen.

In the assisted mode Copilot's own review comes after the ``permissionRequest`` hook, and what it
does not clear becomes a question in the terminal. A finished plan is one too. Both get a web
card; its answer is a key press, as for the other terminals that ask only on their screen.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from omnigent._fork.copilot_native_modes import log_records
from omnigent.harnesses.copilot_native import bridge

if TYPE_CHECKING:
    from omnigent.harnesses.claude_native.bridge import ClaudeNativeToolRelay

_logger = logging.getLogger(__name__)

EXIT_PLAN_TOOL = "exit_plan_mode"
_REQUESTED, _COMPLETED = "permission.requested", "permission.completed"
_POLL_S = 0.5
# How long after the last call left to Copilot's review its question can still come.
_REVIEW_S = 180.0
_KEY_S = 10.0
_NEEDLE_CHARS = 60
# Never the row that goes on in autopilot: the person chose the mode at the start.
_ACCEPT_PLAN = r"(\d)\. Accept plan and continue in Interactive"
_YES, _NO = r"(\d)\. Yes\s*[│┃]", r"(\d)\. No\b"


def _compact(text: str) -> str:
    """Return *text* as it compares with a screen, where a box can wrap it anywhere."""
    return re.sub(r"[\s│┃]+", "", text)


def _press(bridge_dir: Path, row: str, shown: str = "") -> bool:
    """Press the number of *row* once the screen has it, under a question that shows *shown*."""
    deadline = time.monotonic() + _KEY_S
    while time.monotonic() < deadline:
        pane = bridge.capture_copilot_pane(bridge_dir) or ""
        found = re.search(row, pane)
        if found and shown in _compact(pane):
            bridge.send_copilot_pane_keys(bridge_dir, found[1])
            return True
        time.sleep(_POLL_S)
    return False


def accept_plan(bridge_dir: Path) -> None:
    """Accept the plan Copilot is about to show, and go on in its normal mode."""
    threading.Thread(target=_press, args=(bridge_dir, _ACCEPT_PLAN), daemon=True).start()


def _described(request: dict[str, Any]) -> tuple[dict[str, Any], str]:
    """Return *request* as the ``permissionRequest`` hook would, and what its question shows."""
    kind = str(request.get("kind"))
    if command := request.get("fullCommandText"):
        return {"toolName": request.get("shellType") or kind, "toolInput": {"command": command}}, (
            str(command)
        )
    fields = {
        name: request[name]
        for name in ("fileName", "path", "diff", "url", "serverName", "args")
        if request.get(name)
    }
    subject = request.get("toolName") or request.get("url")
    path = str(request.get("fileName") or request.get("path") or "")
    return {
        "toolName": str(request.get("toolName") or kind),
        "toolInput": fields,
    }, str(subject or Path(path).name)


class LeftoverQuestions:
    """Puts on a card what Copilot's review left open, one question after the other."""

    def __init__(
        self,
        relay: ClaudeNativeToolRelay,
        ask: Callable[[dict[str, Any], Callable[[], bool]], tuple[bool, str | None]],
        tell: Callable[[str], None],
    ) -> None:
        """
        :param ask: Shows a card for a question until the second argument says it is gone;
            returns whether it was approved, and why nobody answered it.
        :param tell: Writes a notice into the chat.
        """
        self._relay = relay
        self._ask = ask
        self._tell = tell
        self._lock = threading.Lock()
        self._until = 0.0
        self._running = False

    def expect(self, events_file: Path) -> None:
        """Watch for a question, now that Copilot reviews a call."""
        with self._lock:
            self._until = time.monotonic() + _REVIEW_S
            if self._running:
                return
            self._running = True
        start = events_file.stat().st_size
        threading.Thread(target=self._watch, args=(events_file, start), daemon=True).start()

    def _watch(self, events_file: Path, start: int) -> None:
        while not self._relay._closed.is_set():
            question = _first_open(events_file, start)
            if question is not None:
                try:
                    self._answer(question, events_file, start)
                except Exception:
                    _logger.exception("copilot question could not be answered from the web")
                    bridge.inject_interrupt(self._relay._bridge_dir)
            with self._lock:
                if question is None and time.monotonic() >= self._until:
                    self._running = False
                    return
            time.sleep(_POLL_S)

    def _answer(self, question: dict[str, Any], events_file: Path, start: int) -> None:
        def gone() -> bool:
            first = _first_open(events_file, start)
            return first is None or first["requestId"] != question["requestId"]

        # In autopilot Copilot refuses it at once by itself.
        time.sleep(_POLL_S)
        if gone():
            return
        request, subject = _described(question["permissionRequest"])
        approved, unanswered = self._ask(request, gone)
        if gone():
            return
        shown = _compact(subject)[:_NEEDLE_CHARS]
        pressed = bool(shown) and _press(self._relay._bridge_dir, _YES if approved else _NO, shown)
        deadline = time.monotonic() + _KEY_S
        while pressed and not gone() and time.monotonic() < deadline:
            time.sleep(_POLL_S)
        if not gone():
            bridge.inject_interrupt(self._relay._bridge_dir)
            unanswered = unanswered or "The answer could not be passed on to its terminal."
        if unanswered:
            self._tell(
                f"GitHub Copilot's review did not clear a call ({subject}). {unanswered} The call "
                "did not run and the turn ended."
            )


def _first_open(events_file: Path, start: int) -> dict[str, Any] | None:
    """Return the oldest unanswered question behind *start*: the one on the screen."""
    completed: set[str] = set()
    oldest = None
    for record in log_records(events_file, start, _REQUESTED, _COMPLETED):
        data = record["data"]
        if record["type"] == _COMPLETED:
            completed.add(data["requestId"])
        elif data["requestId"] not in completed:
            oldest = data
    return oldest
