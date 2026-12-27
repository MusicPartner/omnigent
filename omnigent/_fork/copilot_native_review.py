"""Answers for the two questions native Copilot asks only on its screen.

In the assisted mode Copilot's own review comes after the ``permissionRequest`` hook, and what it
does not clear becomes a question in the terminal. A finished plan is one too. Both get a web
card; its answer is a key press, as for the other terminals that ask only on their screen.

The agent writes part of that screen: a file, a command, a path, a plan. So the screen never
chooses the key, it can only hold one back. Escape refuses every question, and in each question
that is approved here the first row is "Yes", for this one time.

Copilot shows a tool's question in front of an older one on a path or a URL, and a key names no
question. So before that key the relay holds every answer of a hook, and no other call may be on
its way to a question.
"""

from __future__ import annotations

import contextlib
import logging
import re
import threading
import time
from collections.abc import Callable, Iterator
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from omnigent._fork.copilot_native_modes import log_records
from omnigent._fork.copilot_native_open_calls import (
    _COMMAND_TOOLS,
    _LOG_TAIL,
    KEY_GOES_IN,
    _Call,
    _is_announced,
    _open_calls,
    announced,
)
from omnigent.harnesses.copilot_native import bridge

if TYPE_CHECKING:
    from omnigent.harnesses.claude_native.bridge import ClaudeNativeToolRelay

_logger = logging.getLogger(__name__)

EXIT_PLAN_TOOL = "exit_plan_mode"
_REQUESTED, _COMPLETED = "permission.requested", "permission.completed"
_SUB_AGENT_RUNS, _MODE_CHANGED = "subagent.started", "session.mode_changed"
_POLL_S = 0.5
# How long after the last call left to Copilot's review its question can still come.
_REVIEW_S = 180.0
_KEY_S = 10.0
# How long an approval waits for other calls that could still ask.
_OTHER_CALLS_S = 60.0
_RENEW_S = 0.5
_REFUSALS = 3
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
_NOT_PASSED_ON = "The answer could not be passed on to its terminal."
_OTHER_CALL = (
    "You approved it, but another call was still at work, and your answer could have approved "
    "that one instead."
)


def _log_end(events_file: Path) -> int:
    """Return where Copilot's log ends. It is created a moment after the first turn begins."""
    from omnigent._fork.copilot_native_turns import _size

    return _size(str(events_file))


def _compact(text: str) -> str:
    """Return *text* as it compares with a screen, where a box can wrap it anywhere."""
    return re.sub(r"[\s│┃]+", "", text)


@contextlib.contextmanager
def _no_hook_answers(bridge_dir: Path) -> Iterator[None]:
    """Hold back every answer of the relay's hooks, for as long as this process lives."""
    over = threading.Event()

    def keep(renew: Callable[[], None]) -> None:
        while not over.wait(_RENEW_S):
            with contextlib.suppress(OSError):
                renew()

    with announced(bridge_dir, KEY_GOES_IN) as renew:
        keeper = threading.Thread(target=keep, args=(renew,), daemon=True)
        keeper.start()
        try:
            yield
        finally:
            over.set()
            keeper.join()


def _no_other_call_can_ask(
    bridge_dir: Path, events_file: Path, own_call: str, *, may_wait_behind: bool
) -> bool:
    """Whether no call but *own_call* can bring a question while the hooks get no answer.

    :param may_wait_behind: Whether another call's question may be open already. Its place is
        known from the log.
    """
    calls = _open_calls(bridge_dir)
    if calls is None:
        return False
    others = {call_id: call for call_id, call in calls.items() if call_id != own_call}
    if not others:
        return True
    harmless: set[str] = set()
    answers: dict[str, dict[str, Any]] = {}
    asked: set[str] = set()
    start = max(0, _log_end(events_file) - _LOG_TAIL)
    for record in log_records(events_file, start, _REQUESTED, _COMPLETED, _SUB_AGENT_RUNS):
        data = record["data"]
        if record["type"] == _COMPLETED:
            answers[data["requestId"]] = record
            continue
        if record["type"] == _SUB_AGENT_RUNS:
            # The call itself only waits; those of its sub-agent have their own entries.
            harmless.add(str(data.get("toolCallId")))
            continue
        call_id = str(data["permissionRequest"].get("toolCallId"))
        if call_id in asked or call_id not in others:
            continue
        asked.add(call_id)
        answer = answers.get(data["requestId"])
        # A file asks for its path first, then for itself, without a hook in between. Only a
        # command that was approved after its last hook asks nothing more.
        if (may_wait_behind and answer is None) or (
            answer is not None and _runs_a_command(others[call_id], data, answer)
        ):
            harmless.add(call_id)
    return others.keys() <= harmless


def _runs_a_command(call: _Call, question: dict[str, Any], answer: dict[str, Any]) -> bool:
    answered_at = datetime.fromisoformat(answer["timestamp"]).timestamp()
    return (
        call.tool in _COMMAND_TOOLS
        and (question.get("promptRequest") or {}).get("kind") == "commands"
        and (answer["data"].get("result") or {}).get("kind") == "approved"
        and 0 < call.answered_at < answered_at
    )


def _asks(pane: str) -> bool:
    """Whether a question holds the screen, and not the chat, which can look like one."""
    from omnigent._fork.copilot_native_pane import _question_open

    return _question_open(pane, bridge)


def interactive_plan(arguments: dict[str, Any]) -> dict[str, Any]:
    """Return a plan's *arguments* so that the first row of its menu is the normal mode.

    The agent could recommend autopilot there, but the person chose the mode at the start.
    """
    return {**arguments, "actions": ["interactive"], "recommendedAction": "interactive"}


def _in_time(done: Callable[[], bool]) -> bool:
    """Wait until *done*; tell whether it came."""
    deadline = time.monotonic() + _KEY_S
    while not done():
        if time.monotonic() >= deadline:
            return False
        time.sleep(_POLL_S)
    return True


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


def _shown_as(question: dict[str, Any], subject: str) -> str:
    """Return the text that names the call in its question."""
    prompt = question.get("promptRequest") or {}
    if prompt.get("kind") != "mcp":
        return subject
    # Copilot's second row. The arguments above it can fill the screen.
    tool = prompt.get("toolTitle") or prompt.get("toolName")
    return f'tool "{tool}" from "{prompt.get("serverName")}"'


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
        # Approved, but another call's question came in front of them.
        self._approved: set[str] = set()
        self._running = False

    def _press_first_row(
        self,
        row: re.Pattern[str],
        subject: str,
        ready: Callable[[], bool],
        done: Callable[[], bool],
        alone: Callable[[], bool] | None = None,
    ) -> str | None:
        """Press ``1`` once Copilot marks *row* in the question on *subject*.

        :param ready: Whether this question is the one on the screen, by Copilot's log.
        :param done: Whether the log shows it as answered.
        :param alone: Whether no other call can ask, for a question that one could overtake.
        :returns: Why the answer did not arrive, ``None`` when it did.
        """
        bridge_dir = self._relay._bridge_dir
        start, end = _compact(subject)[:_NEEDLE_CHARS], _compact(subject)[-_NEEDLE_CHARS:]

        def shown() -> str | None:
            """Return the screen while it shows this question."""
            pane = bridge.capture_copilot_pane(bridge_dir) or ""
            marked = row.match(_compact(pane.rpartition("❯")[2]))
            return _compact(pane) if marked and _asks(pane) and ready() else None

        def press() -> bool:
            bridge.send_copilot_pane_keys(bridge_dir, _FIRST_ROW)
            return _in_time(done)

        why = _NOT_PASSED_ON
        began = time.monotonic()
        limit_s = _KEY_S
        while time.monotonic() - began < limit_s and ready():
            text = shown()
            if text and _MORE_TO_VIEW.search(text):
                bridge.send_copilot_pane_keys(bridge_dir, *_PAGES)
            elif text and (start in text or end in text):
                if alone is None:
                    return None if press() else why
                # First the hold, then the look: a hook that was answered before is in the record.
                with contextlib.suppress(OSError), _no_hook_answers(bridge_dir):
                    if alone():
                        why = _NOT_PASSED_ON
                        if shown() and _is_announced(bridge_dir, KEY_GOES_IN):
                            return None if press() else why
                    else:
                        why, limit_s = _OTHER_CALL, _OTHER_CALLS_S
            time.sleep(_POLL_S)
        return why

    def accept_plan(self, events_file: Path, call_id: str) -> None:
        """Accept the plan Copilot is about to show, and go on in its normal mode."""
        start = _log_end(events_file)
        threading.Thread(
            target=self._accept_plan, args=(events_file, start, call_id), daemon=True
        ).start()

    def _accept_plan(self, events_file: Path, start: int, call_id: str) -> None:
        bridge_dir = self._relay._bridge_dir
        why = self._press_first_row(
            _ACCEPT_PLAN,
            "",
            lambda: True,
            lambda: any(log_records(events_file, start, _MODE_CHANGED)),
            # A question on a path stands in front of the menu, so none may be open.
            lambda: _no_other_call_can_ask(
                bridge_dir, events_file, call_id, may_wait_behind=False
            ),
        )

        def asks() -> bool:
            return _asks(bridge.capture_copilot_pane(bridge_dir) or "")

        # A person may have answered in the terminal, and Escape would stop the turn that runs.
        if why is None or not asks():
            return
        # The first one can meet the question of another call, in front of the menu.
        for _ in range(_REFUSALS):
            bridge.send_copilot_pane_keys(bridge_dir, _REFUSE)
            if _in_time(lambda: not asks()):
                result = "The plan was not carried out."
                break
        else:
            result = "The plan is still open. Answer it in GitHub Copilot's terminal."
        self._tell(f"GitHub Copilot's plan could not be accepted. {why} {result}")

    def expect(self, events_file: Path) -> None:
        """Watch for a question, now that Copilot reviews a call."""
        with self._lock:
            self._until = time.monotonic() + _REVIEW_S
            if self._running:
                return
            self._running = True
        start = _log_end(events_file)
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

    def _alone(self, question: dict[str, Any], events_file: Path) -> Callable[[], bool] | None:
        """Return the check that *question* needs before its key, if another can overtake it."""
        if (question.get("promptRequest") or {}).get("kind") not in _SHOWN_LATER:
            return None  # a new question waits behind it
        own_call = str(question["permissionRequest"].get("toolCallId"))
        return lambda: _no_other_call_can_ask(
            self._relay._bridge_dir, events_file, own_call, may_wait_behind=True
        )

    def _answer(self, question: dict[str, Any], events_file: Path, start: int) -> None:
        bridge_dir, request_id = self._relay._bridge_dir, question["requestId"]

        def on_screen() -> bool:
            questions = _open_questions(events_file, start)
            return bool(questions) and questions[0]["requestId"] == request_id

        def outcome() -> str | None:
            """Return how the question ended by Copilot's log, ``None`` while it is open."""
            for record in log_records(events_file, start, _COMPLETED):
                if record["data"]["requestId"] == request_id:
                    return str((record["data"].get("result") or {}).get("kind"))
            return None

        def ended() -> bool:
            return outcome() is not None

        # In autopilot Copilot refuses it at once by itself.
        time.sleep(_POLL_S)
        if not on_screen():
            return
        request, subject = _described(question["permissionRequest"])
        try:
            if request_id in self._approved:
                approved, unanswered = True, None
            else:
                approved, unanswered = self._ask(request, lambda: not on_screen())
        except Exception:
            _logger.exception("copilot question could not be shown in the web")
            approved, unanswered = False, "Its approval request could not be shown."
        self._approved.discard(request_id)
        if approved:
            unanswered = _NOT_PASSED_ON
            if subject.strip() and _approvable(question):
                unanswered = self._press_first_row(
                    _YES,
                    _shown_as(question, subject),
                    on_screen,
                    ended,
                    self._alone(question, events_file),
                )
            if unanswered is None:
                return
        # Answered in the terminal, or behind another question: that one gets its card first.
        if not on_screen():
            if approved and not ended():
                self._approved.add(request_id)
            return
        bridge.send_copilot_pane_keys(bridge_dir, _REFUSE)
        if not _in_time(ended):
            bridge.inject_interrupt(bridge_dir)
            _in_time(ended)
        refused = (outcome() or "").startswith(("denied", "cancelled"))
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
