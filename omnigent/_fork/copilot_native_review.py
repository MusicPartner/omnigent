"""Answers for the two questions native Copilot asks only on its screen.

In the assisted mode Copilot's own review comes after the ``permissionRequest`` hook, and what it
does not clear becomes a question in the terminal. A finished plan is one too. Both get a web
card; its answer is a key press, as for the other terminals that ask only on their screen.

The agent writes part of that screen: a file, a command, a path, a plan. So the screen never
chooses the key, it can only hold one back. Escape refuses every question, and in each question
that is approved here the first row is "Yes", for this one time.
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
_FIRST_ROW, _REFUSE = "1", "Escape"
# Copilot takes no "Yes" to a long command before its end was on the screen.
_MORE_TO_VIEW = re.compile(r"pgdn/spacetoviewbeforeapproving|view\d+moretoapprove")
_PAGES = ("NPage",) * 5
# The marked row, without its blanks. "Yes, and ..." is never the first one.
_YES = re.compile(r"1\.Yes(?!,)")
_ACCEPT_PLAN = re.compile(r"1\.AcceptplanandcontinueinInteractive")
# The questions whose first row is "Yes". The others, as those of extensions, are only refused.
_APPROVABLE = frozenset({"commands", "write", "mcp", "path", "url"})
# Copilot shows the questions of tools first, then these; those of one kind in the log's order.
_SHOWN_LATER = {"hook": 1, "path": 2, "url": 3}


def _compact(text: str) -> str:
    """Return *text* as it compares with a screen, where a box can wrap it anywhere."""
    return re.sub(r"[\s│┃]+", "", text)


def _press_first_row(
    bridge_dir: Path, row: re.Pattern[str], subject: str, ready: Callable[[], bool]
) -> bool:
    """Press ``1`` once Copilot marks *row* in the question on *subject*; tell whether it did."""
    start, end = _compact(subject)[:_NEEDLE_CHARS], _compact(subject)[-_NEEDLE_CHARS:]
    deadline = time.monotonic() + _KEY_S
    while time.monotonic() < deadline:
        pane = bridge.capture_copilot_pane(bridge_dir) or ""
        text = _compact(pane)
        if row.match(_compact(pane.rpartition("❯")[2])) and _asks(pane) and ready():
            if _MORE_TO_VIEW.search(text):
                bridge.send_copilot_pane_keys(bridge_dir, *_PAGES)
            elif start in text or end in text:
                bridge.send_copilot_pane_keys(bridge_dir, _FIRST_ROW)
                return True
        time.sleep(_POLL_S)
    return False


def _asks(pane: str) -> bool:
    """Whether a question holds the screen, and not the chat, which can look like one."""
    from omnigent._fork.copilot_native_pane import _question_open

    return _question_open(pane, bridge)


def interactive_plan(arguments: dict[str, Any]) -> dict[str, Any]:
    """Return a plan's *arguments* so that the first row of its menu is the normal mode.

    The agent could recommend autopilot there, but the person chose the mode at the start.
    """
    return {**arguments, "actions": ["interactive"], "recommendedAction": "interactive"}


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

    def accept_plan(self, events_file: Path) -> None:
        """Accept the plan Copilot is about to show, and go on in its normal mode."""
        start = events_file.stat().st_size
        threading.Thread(target=self._accept_plan, args=(events_file, start), daemon=True).start()

    def _accept_plan(self, events_file: Path, start: int) -> None:
        bridge_dir = self._relay._bridge_dir
        # The same key would approve a call that Copilot asks about at this moment.
        if _press_first_row(
            bridge_dir, _ACCEPT_PLAN, "", lambda: not _open_questions(events_file, start)
        ):
            return
        # A person may have answered in the terminal, and Escape would stop the turn that runs.
        if _asks(bridge.capture_copilot_pane(bridge_dir) or ""):
            bridge.send_copilot_pane_keys(bridge_dir, _REFUSE)
            self._tell(
                "Your approval of the plan could not be passed on to GitHub Copilot's terminal, "
                "so the turn was ended."
            )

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
            questions = _open_questions(events_file, start)
            if questions:
                try:
                    self._answer(questions[0], events_file, start)
                except Exception:
                    _logger.exception("copilot question could not be answered from the web")
            with self._lock:
                if not questions and time.monotonic() >= self._until:
                    self._running = False
                    return
            time.sleep(_POLL_S)

    def _answer(self, question: dict[str, Any], events_file: Path, start: int) -> None:
        bridge_dir, request_id = self._relay._bridge_dir, question["requestId"]

        def on_screen() -> bool:
            questions = _open_questions(events_file, start)
            return bool(questions) and questions[0]["requestId"] == request_id

        def outcome() -> str | None:
            """Return how the question ended by Copilot's log, ``None`` when it stays open."""
            deadline = time.monotonic() + _KEY_S
            while time.monotonic() < deadline:
                for record in log_records(events_file, start, _COMPLETED):
                    if record["data"]["requestId"] == request_id:
                        return str((record["data"].get("result") or {}).get("kind"))
                time.sleep(_POLL_S)
            return None

        # In autopilot Copilot refuses it at once by itself.
        time.sleep(_POLL_S)
        if not on_screen():
            return
        request, subject = _described(question["permissionRequest"])
        try:
            approved, unanswered = self._ask(request, lambda: not on_screen())
        except Exception:
            _logger.exception("copilot question could not be shown in the web")
            approved, unanswered = False, "Its approval request could not be shown."
        if approved:
            passed_on = (
                bool(subject.strip())
                and _approvable(question)
                and _press_first_row(bridge_dir, _YES, subject, on_screen)
                and outcome() is not None
            )
            if passed_on:
                return
            unanswered = "The answer could not be passed on to its terminal."
        # Answered in the terminal, or behind another question: that one gets its card first.
        if not on_screen():
            return
        bridge.send_copilot_pane_keys(bridge_dir, _REFUSE)
        ended = outcome()
        if ended is None:
            bridge.inject_interrupt(bridge_dir)
            ended = outcome()
        refused = ended is not None and ended.startswith(("denied", "cancelled"))
        if unanswered or not refused:
            result = (
                "The call did not run and the turn ended."
                if refused
                else "It is not known whether the call ran. Look at GitHub Copilot's terminal."
            )
            self._tell(
                f"GitHub Copilot's review did not clear a call ({subject}). "
                f"{unanswered or 'You refused it.'} {result}"
            )


def _approvable(question: dict[str, Any]) -> bool:
    """Whether the first row of *question* allows this one call and nothing else."""
    request, prompt = question["permissionRequest"], question.get("promptRequest") or {}
    # For a call that leaves the sandbox the first row can open a folder for good.
    leaves_sandbox = request.get("requestSandboxBypass") or prompt.get("requestSandboxBypass")
    return prompt.get("kind") in _APPROVABLE and not leaves_sandbox


def _open_questions(events_file: Path, start: int) -> list[dict[str, Any]]:
    """Return the unanswered questions behind *start*, the one on the screen first."""
    completed: set[str] = set()
    questions: list[dict[str, Any]] = []
    for record in log_records(events_file, start, _REQUESTED, _COMPLETED):
        data = record["data"]
        if record["type"] == _COMPLETED:
            completed.add(data["requestId"])
        elif data["requestId"] not in completed:
            questions.insert(0, data)
    return sorted(
        questions,
        key=lambda data: _SHOWN_LATER.get((data.get("promptRequest") or {}).get("kind", ""), 0),
    )
