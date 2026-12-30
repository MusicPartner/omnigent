"""Answers for the questions native Copilot asks only on its screen.

In the assisted mode Copilot's own review comes after the ``permissionRequest`` hook, and what it
does not clear becomes a question in the terminal. In every mode a tool that only reads asks there
for a path outside the workspace, a finished plan asks there too, and so does a call for which a
hook answers ``ask``, ours or one of the repository. All of them get a web card;
its answer is a key press, as for the other terminals that ask only on their screen. Copilot need
not call our hook before it asks, so the log is read from a message on until the turn ends.

The agent writes part of that screen: a file, a command, a path, a plan. So the screen never
chooses the key, it can only hold one back. Escape refuses every question, and in each question
that is approved here the first row is "Yes": for this call, and in the assisted mode also for the
same read of the same file later.

A key names no question. Copilot shows a tool's question in front of an older one on a path or a
URL, and a person can answer one in the terminal at the same moment. So every open question gets
its card at once, and "Yes" is pressed only when a person approved all of them: whichever it
meets, it was approved. Before that key the relay holds every answer of a hook, and no other call
may be on its way to a question. Escape ends the turn with all its calls, or the sub-agent that
asks, so a refusal is passed on first, and no approved call begins only to be stopped.
"""

from __future__ import annotations

import contextlib
import functools
import json
import logging
import math
import re
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from omnigent._fork.copilot_native_calls import same_call
from omnigent._fork.copilot_native_open_calls import (
    _COMMAND_TOOLS,
    _LOG_TAIL,
    KEY_GOES_IN,
    _Call,
    _is_announced,
    _open_calls,
    announced,
)
from omnigent._fork.copilot_native_state import _read_bytes, _records
from omnigent.harnesses.copilot_native import bridge

if TYPE_CHECKING:
    from omnigent.harnesses.claude_native.bridge import ClaudeNativeToolRelay

_logger = logging.getLogger(__name__)

EXIT_PLAN_TOOL = "exit_plan_mode"
_REQUESTED, _COMPLETED = "permission.requested", "permission.completed"
_CALL_BEGINS, _CALL_ENDS = "tool.execution_start", "tool.execution_complete"
_SUB_AGENT_RUNS, _ABORTED = "subagent.started", "abort"
_MODE_CHANGED = "session.mode_changed"
# How Autopilot refuses what the review did not clear, instead of asking.
_NOBODY_TO_ASK = "denied-no-approval-rule-and-could-not-request-from-user"
_POLL_S = 0.5
_KEY_POLL_S = 0.1
# How long after the last hook a question can still come.
_REVIEW_S = 180.0
_KEY_S = 10.0
# How long an approval waits for other calls that could still ask.
_OTHER_CALLS_S = 60.0
# A tool's new question waits behind the one on the screen. So for a key to that one, a call
# that did not ask for this long after its last hook counts as past its questions.
_QUIET_S = 20.0
# How long the log needs to show everything that one key ended.
_SETTLE_S = 0.5
# How long after an approval's key a question can end that this key answered.
_KEY_LANDS_S = 1.5
# How long Copilot's log is still before its screen is looked at for a question without a card.
_UNSEEN_S = 5.0
_RENEW_S = 0.5
_NEEDLE_CHARS = 60
_SHOWN_CHARS = 200
# A terminal of so many rows shows a question with the call that it is about.
_ROOM_ROWS = 40
# How long Copilot may take to draw a question again in a resized terminal.
_REDRAW_S = 1.5
_FIRST_ROW, _REFUSE = "1", "Escape"
# Copilot takes no "Yes" to a long command before its end was on the screen.
_MORE_TO_VIEW = re.compile(r"pgdn/spacetoviewbeforeapproving|view\d+moretoapprove")
_PAGES = ("NPage",) * 5
_PLAN_MENU = "Acceptplanandcontinuein"
_ACCEPT_PLAN = re.compile(rf"1\.{_PLAN_MENU}Interactive")
# The questions whose first row is "Yes". The others, as those of extensions, are only refused.
_APPROVABLE = frozenset({"commands", "write", "mcp", "path", "url", "hook"})
# A hook's question as a screen without blanks shows it: its title, what it asks and the marked
# row. The borders of its box are as wide as the terminal.
_HOOK_TITLE = re.compile("Hookpermissionrequest─+")
_HOOK_ASKS, _HOOK_YES = "Doyouwanttoallowthistoolcall?", "❯1.Yes"
_EDGES = re.compile("(?<=[╭╰])─+(?=[╮╯])")
# What says that it goes on below, with ``↑`` when it does above too, and that it was paged to
# its end.
_MORE_BELOW = re.compile(r"(↑\d+above·)?↓\d+morelines?below·pgdn/spacetoviewbeforeapproving$")
_AT_THE_END = re.compile(r"↑\d+lines?above·pguptoscrollup$")
# Copilot shows the code of this tool formatted anew: it can add or drop these marks.
_PROGRAM = "run_program"
_FORMAT_MARKS = re.compile("[;,()]+")
# Copilot shows the questions of tools first, then these; those of one kind in the log's order.
_SHOWN_LATER = {"hook": 1, "path": 2, "url": 3}
_NOT_PASSED_ON = "You approved it, but the answer could not be passed on to its terminal."
_NOT_READ = f"{_NOT_PASSED_ON} If that terminal is small, make it larger before you try again."
_OTHER_CALL = (
    "You approved it, but another call was still at work, and your answer could have approved "
    "that one instead."
)
_GO_ON = "Write what GitHub Copilot should do now, for example to try it again."


def _log_end(events_file: Path) -> int:
    """Return where Copilot's log ends. It is created a moment after the first turn begins."""
    from omnigent._fork.copilot_native_turns import _size

    return _size(str(events_file))


def _log_tail(events_file: Path, *kinds: str) -> Iterator[dict[str, Any]]:
    """Yield the last records of *kinds*, the newest first."""
    try:
        data = _read_bytes(events_file, max(0, _log_end(events_file) - _LOG_TAIL))
    except OSError:
        return
    for _, record in reversed(_records(data, sub_agents=True)):
        if record.get("type") in kinds:
            yield record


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
    bridge_dir: Path,
    events_file: Path,
    approved: set[str],
    on_a_card: Callable[[str, dict[str, Any]], bool],
    quiet_s: float = math.inf,
) -> bool:
    """Whether no call but those *approved* can bring a new question while the hooks get no answer.

    :param on_a_card: Whether a hook still waits for a person's answer to a call.
    :param quiet_s: After how many seconds without a hook or a question a call asks no more.
    """
    calls = _open_calls(bridge_dir)
    if calls is None:
        return False
    others = {call_id: call for call_id, call in calls.items() if call_id not in approved}
    if not others:
        return True
    harmless: set[str] = set()
    last_step = {call_id: call.answered_at for call_id, call in others.items()}
    answers: dict[str, dict[str, Any]] = {}
    asked: set[str] = set()
    for record in _log_tail(events_file, _REQUESTED, _COMPLETED, _SUB_AGENT_RUNS, _CALL_BEGINS):
        data = record["data"]
        call_id = str(data.get("toolCallId"))
        if record["type"] == _COMPLETED:
            answers[data["requestId"]] = record
        elif record["type"] == _SUB_AGENT_RUNS:
            # The call itself only waits; those of its sub-agent have their own entries.
            harmless.add(call_id)
        elif record["type"] == _CALL_BEGINS:
            if call_id in others and on_a_card(str(data.get("toolName")), data["arguments"]):
                harmless.add(call_id)
        else:
            call_id = str(data["permissionRequest"].get("toolCallId"))
            if call_id in asked or call_id not in others:
                continue
            asked.add(call_id)
            answer = answers.get(data["requestId"])
            # An open question has its card. A file asks for its path first, then for itself,
            # without a hook in between. Only a command, or a call approved on a hook's question,
            # that was approved after its last hook asks nothing more.
            if answer is None or _asks_no_more(others[call_id], data, answer):
                harmless.add(call_id)
            else:
                last_step[call_id] = max(last_step[call_id], _written_at(answer))
    return all(
        call_id in harmless or (others[call_id].answered_at and time.time() - last >= quiet_s)
        for call_id, last in last_step.items()
    )


def _asks_no_more(call: _Call, question: dict[str, Any], answer: dict[str, Any]) -> bool:
    """Whether *call* was approved after its last hook and Copilot asks nothing more for it.

    A command then only runs. After a hook's question Copilot 1.0.129 asks no other one for the
    call, and it runs no call of an answer before each question of that answer has its own
    answer: waiting for this one to end would hold the next approval for good.
    """
    kind = (question.get("promptRequest") or {}).get("kind")
    return (
        (kind == "hook" or (kind == "commands" and call.tool in _COMMAND_TOOLS))
        and _result(answer) == "approved"
        and 0 < call.answered_at < _written_at(answer)
    )


def _result(completed: dict[str, Any]) -> str:
    return str((completed["data"].get("result") or {}).get("kind"))


def _written_at(record: dict[str, Any]) -> float:
    return datetime.fromisoformat(record["timestamp"]).timestamp()


def _asks(pane: str) -> bool:
    """Whether a question holds the screen, and not the chat, which can look like one."""
    from omnigent._fork.copilot_native_pane import _question_open

    return _question_open(pane, bridge)


def interactive_plan(arguments: dict[str, Any]) -> dict[str, Any]:
    """Return a plan's *arguments* so that the first row of its menu is the normal mode.

    The agent could recommend autopilot there, but the person chose the mode at the start.
    """
    return {**arguments, "actions": ["interactive"], "recommendedAction": "interactive"}


def _in_time(done: Callable[[], bool], limit_s: float | None = None) -> bool:
    """Wait until *done*; tell whether it came."""
    deadline = time.monotonic() + (_KEY_S if limit_s is None else limit_s)
    while not done():
        if time.monotonic() >= deadline:
            return False
        time.sleep(_KEY_POLL_S)
    return True


@contextlib.contextmanager
def _room_to_read(bridge_dir: Path, readable: Callable[[], bool]) -> Iterator[None]:
    """Give a low terminal more rows while its question cannot be read, then its own again.

    A low terminal scrolls the call out of the question, and no key may go to a call unread.
    """
    info = None if readable() else bridge.read_tmux_info(bridge_dir)
    if info is None:
        yield
        return
    from omnigent.native.mux import mux_program

    socket_path, target = info["socket_path"], info["tmux_target"]

    def ask(*args: str) -> str:
        done = bridge.subprocess.run(
            [mux_program(), "-S", socket_path, *args],
            check=False,
            capture_output=True,
            text=True,
            timeout=bridge._TMUX_SEND_TIMEOUT_S,
        )
        return done.stdout.strip() if done.returncode == 0 else ""

    def resize(rows: int) -> None:
        bridge._run_tmux(socket_path, "resize-window", "-t", target, "-y", str(rows))

    policy = ""
    try:
        rows = int(ask("display-message", "-p", "-t", target, "#{window_height}"))
        # A resize makes this "manual", and a person's terminal would no longer set the size.
        policy = ask("show-options", "-w", "-v", "-t", target, "window-size")
    except (ValueError, OSError, subprocess.SubprocessError):
        rows = 0
    if not 0 < rows < _ROOM_ROWS:
        yield
        return
    try:
        try:
            resize(_ROOM_ROWS)
            _in_time(readable, _REDRAW_S)
        except (OSError, RuntimeError):
            _logger.warning("copilot terminal could not be made taller", exc_info=True)
        yield
    finally:
        restore = (
            ("-w", "-t", target, "window-size", policy)
            if policy
            else ("-wu", "-t", target, "window-size")
        )
        with contextlib.suppress(OSError, RuntimeError):
            resize(rows)
            bridge._run_tmux(socket_path, "set-option", *restore)


def _kind(question: dict[str, Any]) -> str:
    return str((question.get("promptRequest") or {}).get("kind"))


def _described(question: dict[str, Any]) -> dict[str, Any]:
    """Return *question* as the ``permissionRequest`` hook would send it."""
    request = question["permissionRequest"]
    kind = str(request.get("kind"))
    if _kind(question) == "hook":
        arguments = request.get("toolArgs")
        given = arguments if isinstance(arguments, dict) else {"input": arguments}
        described = {"toolName": str(request.get("toolName")), "toolInput": given}
        extra = {name: request.get(name) for name in ("toolCallId", "hookMessage")}
        extra["agentId"] = question.get("agentId")
        return described | {name: value for name, value in extra.items() if value}
    if command := request.get("fullCommandText"):
        return {"toolName": request.get("shellType") or kind, "toolInput": {"command": command}}
    if kind == "read" and _kind(question) == "path":
        kind = "read outside the workspace"
    fields = ("fileName", "path", "diff", "url", "serverName", "args")
    return {
        "toolName": str(request.get("toolName") or kind),
        "toolInput": {name: request[name] for name in fields if request.get(name)},
    }


def _name(question: dict[str, Any]) -> str:
    """Return what a notice calls the call of *question*."""
    request = question["permissionRequest"]
    fields = ("fullCommandText", "toolName", "url", "fileName", "path", "kind")
    name = next((str(request[field]) for field in fields if request.get(field)), "")
    line = " ".join(name.split())
    return line if len(line) <= _SHOWN_CHARS else line[:_SHOWN_CHARS] + "..."


def _shown_as(question: dict[str, Any]) -> str:
    """Return the text that names the call on the screen of its *question*."""
    request, prompt = question["permissionRequest"], question.get("promptRequest") or {}
    if prompt.get("kind") == "mcp":
        # Copilot's second row. The arguments above it can fill the screen.
        tool = prompt.get("toolTitle") or prompt.get("toolName")
        return f'tool "{tool}" from "{prompt.get("serverName")}"'
    if prompt.get("kind") == "hook":
        return _in_a_hooks_box(request)
    if command := request.get("fullCommandText"):
        return str(command)
    path = str(request.get("fileName") or request.get("path") or "")
    return str(request.get("toolName") or request.get("url") or Path(path).name or path)


def _in_a_hooks_box(request: dict[str, Any]) -> str:
    """Return what the box of Copilot 1.0.129 holds, without the blanks of its indented JSON."""
    tool, arguments = f"Tool:{_visible(str(request.get('toolName')))}", request.get("toolArgs")
    if "toolArgs" not in request:
        return tool
    if isinstance(arguments, str):
        return f"{tool}Args:{_visible(arguments, keep='\t\n')}"
    if program := _program(request):
        rest = dict(program)
        code = _visible(rest.pop("code"), keep="\t\n")
        says = rest.pop("description") if isinstance(rest.get("description"), str) else ""
        return f"{tool}{_visible(says.strip())}{code}{_json(rest) if rest else ''}"
    return f"{tool}Args:{_json(arguments)}"


def _program(request: dict[str, Any]) -> dict[str, Any] | None:
    """Return the arguments of a call that Copilot shows as code, ``None`` for any other."""
    arguments = request.get("toolArgs")
    if request.get("toolName") != _PROGRAM or not isinstance(arguments, dict):
        return None
    return arguments if isinstance(arguments.get("code"), str) else None


def _json(value: object) -> str:
    text = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return re.sub("[\x7f-\x9f]", lambda found: f"\\u{ord(found[0]):04x}", text)


def _visible(text: str, keep: str = "") -> str:
    """Return *text* with its control characters but *keep* as Copilot shows them."""

    def show(found: re.Match[str]) -> str:
        code = ord(found[0])
        if found[0] in keep:
            return found[0]
        if code < 0x20:
            return chr(0x2400 + code)
        return "\u2421" if code == 0x7F else f"\\u{code:04x}"

    return re.sub("[\x00-\x1f\x7f-\x9f\u2028\u2029]", show, text)


_Look = Callable[[str, bool], bool]


def _shows(question: dict[str, Any]) -> tuple[_Look, _Look]:
    """Return two looks at a screen without its blanks, for the call of *question*.

    The first tells of a screen whose question goes on below whether the start of the call counts
    as seen, before the screen is paged. The second tells whether "Yes" may go to the screen.
    Each is told whether the start was seen.
    """
    call = _compact(_shown_as(question))
    if _kind(question) == "hook":
        says = _compact(str(question["permissionRequest"].get("hookMessage") or ""))
        body = _EDGES.sub("", f"{says}╭╮{call}╰╯")
        box = _EDGES.sub("", f"╭╮{call}╰╯")
        head = _EDGES.sub("", f"{says}╭╮{call[:_NEEDLE_CHARS]}")
        drop = _FORMAT_MARKS if _program(question["permissionRequest"]) else None
        body, box, head = (drop.sub("", text) if drop else text for text in (body, box, head))
        return (
            functools.partial(_starts_hooked, body, len(head), drop),
            functools.partial(_shows_hooked, body, len(box), drop),
        )
    needles = call[:_NEEDLE_CHARS], call[-_NEEDLE_CHARS:]

    def named(text: str, _paged: bool) -> bool:
        return any(needle in text for needle in needles)

    return named, lambda text, paged: paged or named(text, paged)


def _hook_view(text: str) -> str | None:
    """Return what *text* shows between the title of a hook's question and what it asks."""
    above, asks, below = text.rpartition(_HOOK_ASKS)
    parts = _HOOK_TITLE.split(above)
    # One marked "Yes", right under it: a question that is only drawn has its rows before those.
    if not (asks and len(parts) > 1 and below.startswith(_HOOK_YES)):
        return None
    return _EDGES.sub("", parts[-1]) if below.count(_HOOK_YES) == 1 else None


def _starts_hooked(
    body: str, least: int, drop: re.Pattern[str] | None, text: str, paged: bool
) -> bool:
    """Whether a screen that goes on below shows *body* from its start, far enough into the call.

    A middle page of a very long one keeps what an earlier screen showed.
    """
    view = _hook_view(text)
    note = _MORE_BELOW.search(view) if view else None
    if view is None or note is None:
        return False
    if note[1]:
        return paged
    above = view[: note.start()]
    above = drop.sub("", above) if drop else above
    return len(above) >= least and body.startswith(above)


def _shows_hooked(
    body: str, box: int, drop: re.Pattern[str] | None, text: str, paged: bool
) -> bool:
    """Whether "Yes" may go to *text*, a hook's question on the call that ends *body*.

    That every question open in Copilot's log was approved, the log guarantees, and the key is
    pressed only then. The screen adds a look for one that the log does not have yet: the hook's
    words and the box, compared as a whole, or after paging from their start and at their end.
    It cannot tell what paging skipped, nor a text that is drawn exactly like this question.

    :param box: How many characters of *body* are the box with the call.
    :param drop: What neither *body* nor the screen is compared by.
    """
    view = _hook_view(text)
    if view is None:
        return False
    note = _AT_THE_END.search(view)
    view = view[: note.start()] if note else view
    view = drop.sub("", view) if drop else view
    if note is None:
        return view == body
    # The start was seen before the paging, or all of the box is here.
    return body.endswith(view) and (len(view) > box or (paged and len(view) >= _NEEDLE_CHARS))


def _approvable(question: dict[str, Any]) -> bool:
    """Whether the first row of *question* is a "Yes" that opens nothing else."""
    request, prompt = question["permissionRequest"], question.get("promptRequest") or {}
    # For a call that leaves the sandbox the first row can open a folder for good.
    leaves_sandbox = request.get("requestSandboxBypass") or prompt.get("requestSandboxBypass")
    return bool(_shown_as(question).strip()) and (
        prompt.get("kind") in _APPROVABLE and not leaves_sandbox
    )


def refused_in_autopilot(events_file: Path, payload: dict[str, Any]) -> bool:
    """Whether Autopilot refused the call of *payload* before, because it asks nobody.

    A call that comes again after that gets a card from its hook.
    """
    refused: set[str] = set()
    for record in _log_tail(events_file, _COMPLETED, _CALL_BEGINS):
        data = record["data"]
        call_id = str(data.get("toolCallId"))
        if record["type"] == _COMPLETED:
            if _result(record) == _NOBODY_TO_ASK:
                refused.add(call_id)
        elif call_id in refused and same_call(data["toolName"], data["arguments"], payload):
            return True
    return False


class _Log:
    """What Copilot's log says about its questions, from the first hook on."""

    def __init__(self, path: Path) -> None:
        self.path = path
        end = _log_end(path)
        start = max(0, end - _LOG_TAIL)
        # From the last whole line on: another call's question can just be written.
        self._read_to = start + _read_bytes(path, start).rfind(b"\n") + 1 if end else 0
        #: The open questions, the oldest first.
        self.open: dict[str, dict[str, Any]] = {}
        #: Each question that ended, with the record of its end.
        self.ended: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {}
        #: Whether each call that ended was successful.
        self.calls: dict[str, bool] = {}
        #: When the main agent's turn was stopped last, and when it got another mode.
        self.stopped_at = self.mode_changed_at = 0.0
        #: Whether the main agent is at work, and since when the log has nothing new.
        self.turn_open = False
        self.quiet_since = time.monotonic()
        # Whether its last answer asked for no tool, so that the turn ends with it.
        self._answered: bool | None = None

    def read(self) -> None:
        """Read what is new."""
        try:
            data = _read_bytes(self.path, self._read_to)
        except FileNotFoundError:
            return
        for end, record in _records(data, self._read_to, sub_agents=True):
            self._read_to, self.quiet_since = end, time.monotonic()
            kind, content = record.get("type"), record.get("data") or {}
            if agent := record.get("agentId"):
                content = {**content, "agentId": agent}
            else:
                self._follow_turn(kind, content)
            if kind == _REQUESTED:
                self.open[content["requestId"]] = content
            elif kind == _COMPLETED:
                if question := self.open.pop(content["requestId"], None):
                    self.ended[content["requestId"]] = (question, record)
            elif kind == _CALL_ENDS:
                self.calls[str(content.get("toolCallId"))] = bool(content.get("success"))
            elif kind == _ABORTED and not record.get("agentId"):
                self.stopped_at = _written_at(record)
            elif kind == _MODE_CHANGED:
                self.mode_changed_at = _written_at(record)

    def _follow_turn(self, kind: object, content: dict[str, Any]) -> None:
        if kind == "assistant.turn_start":
            self.turn_open, self._answered = True, None
        elif kind == "assistant.message":
            self._answered = self._answered is not False and not content.get("toolRequests")
        elif kind in (_ABORTED, "session.error", "session.shutdown") or (
            kind == "assistant.turn_end" and self._answered
        ):
            self.turn_open = False

    def in_order(self) -> list[str]:
        """Return the open questions, the one on the screen first."""
        return sorted(self.open, key=lambda key: _SHOWN_LATER.get(_kind(self.open[key]), 0))

    def have_ended(self, questions: list[str]) -> bool:
        self.read()
        return self.ended.keys() >= set(questions)

    def did_not_run(self, question: str) -> bool:
        ended = self.ended.get(question)
        return ended is not None and _result(ended[1]).startswith(("denied", "cancelled"))


@dataclass
class _Card:
    """A question, and what a person answered.

    :param approved: ``None`` until there is an answer.
    :param why_not: Why the call may not run, when the person did not refuse it.
    """

    question: dict[str, Any]
    is_shown: bool = False
    approved: bool | None = None
    why_not: str | None = None


@dataclass
class _Plan:
    """A plan that a person approved and Copilot has not begun yet."""

    call_id: str
    approved_at: float
    why_not: str = "The turn ended before GitHub Copilot began with it."


class LeftoverQuestions:
    """Puts on a card what Copilot asks only in its terminal, and passes the answers on."""

    def __init__(
        self,
        relay: ClaudeNativeToolRelay,
        ask: Callable[[dict[str, Any], Callable[[], bool]], tuple[bool, str | None]],
        tell: Callable[[str], None],
        on_a_card: Callable[[str, dict[str, Any]], bool],
    ) -> None:
        """
        :param ask: Shows a card for a question until the second argument says it is gone;
            returns whether it was approved, and why nobody answered it.
        :param tell: Writes a notice into the chat.
        :param on_a_card: Whether a hook still waits for a person's answer to a call.
        """
        self._relay = relay
        self._ask = ask
        self._tell = tell
        self._on_a_card = on_a_card
        self._lock = threading.Lock()
        self._until = 0.0
        self._running = False
        self._log: _Log
        self._cards: dict[str, _Card] = {}
        self._plan: _Plan | None = None
        # The request each call was approved for.
        self._approved: dict[str, dict[str, Any]] = {}
        # The ended questions that were looked at, and the calls of Autopilot that were told.
        self._seen: set[str] = set()
        self._told: set[str] = set()
        # What the next key is for, why it cannot be pressed, and since when.
        self._due: tuple[tuple[str, str], float] | None = None
        # The subject that stood on the screen before its question was paged to the end.
        self._paged = ""
        # Whether the terminal asks something that has no card, and when to look for one.
        self._unseen, self._look_at = False, 0.0
        # Since when the log had nothing new as a look found a question on the screen.
        self._drawn_since: float | None = None
        # Until when the last "Yes" can still approve something.
        self._lands_until = 0.0

    def expect(self, events_file: Path, *, begins_turn: bool = False) -> None:
        """Watch for a question, now that a call goes on to Copilot.

        :param begins_turn: Whether it is a message, so until the turn ends.
        """
        with self._lock:
            self._until = time.monotonic() + _REVIEW_S
            if not self._running or self._log.path != events_file:
                self._log, self._plan = _Log(events_file), None
            self._log.turn_open |= begins_turn
            if self._running:
                return
            self._running = True
        threading.Thread(target=self._watch, daemon=True).start()

    def accept_plan(self, events_file: Path, call_id: str) -> None:
        """Accept the plan Copilot is about to show, and go on in its normal mode."""
        self.expect(events_file)
        self._plan = _Plan(call_id, time.time())

    def _watch(self) -> None:
        while not self._relay._closed.is_set():
            log = self._log
            try:
                self._look(log)
            except Exception:
                _logger.exception("copilot question could not be answered from the web")
            key_lands = time.time() <= self._lands_until
            with self._lock:
                waits = log.open or self._plan or key_lands or log.turn_open
                if not waits and time.monotonic() >= self._until:
                    self._running = False
                    return
            time.sleep(_KEY_POLL_S if key_lands else _POLL_S)

    def _look(self, log: _Log) -> None:
        """Do what is next for the open questions, then for the plan."""
        log.read()
        self._stop_unseen(log)
        self._tell_what_autopilot_refused(log)
        questions = log.in_order()
        self._cards = {key: self._card(log, key) for key in questions}
        answers = {card.approved for card in self._cards.values()}
        if False in answers:
            self._refuse(log, questions)
        elif answers == {True}:
            self._approve(log, questions)
        elif not questions and self._plan:
            self._accept(log, self._plan)
        else:
            self._due = None
            if not questions and log.turn_open:
                self._tell_of_an_unseen_question(log)

    def _tell_of_an_unseen_question(self, log: _Log) -> None:
        """Say so when the terminal asks something that the log does not have.

        Nobody can tell then what a key would answer, so a person has to do it there. Copilot
        draws a question before its record can be read, so it takes two looks without a new record.
        """
        if time.monotonic() < max(self._look_at, log.quiet_since + _UNSEEN_S):
            return
        self._look_at = time.monotonic() + _UNSEEN_S
        asks = _asks(bridge.capture_copilot_pane(self._relay._bridge_dir) or "")
        log.read()
        has_no_record = asks and self._drawn_since == log.quiet_since
        if has_no_record and not self._unseen:
            self._tell(
                "GitHub Copilot waits for an answer to a question in its terminal. The question "
                "cannot be shown here. Open the terminal and answer it there."
            )
        # Told once, however many records of other work follow while it stays open.
        self._unseen = asks and (self._unseen or has_no_record)
        self._drawn_since = log.quiet_since if asks else None

    def _card(self, log: _Log, key: str) -> _Card:
        question = log.open[key]
        card = self._cards.get(key)
        if card is None:
            # A file or a command asks for a path outside the workspace, then for itself.
            before = self._approved.get(_call_id(question))
            same = before == question["permissionRequest"]
            return _Card(question, is_shown=same, approved=True if same else None)
        if not card.is_shown:
            # Still open at the second look: a question that the review answers ends at once.
            card.is_shown = True
            threading.Thread(target=self._fill, args=(log, key, card), daemon=True).start()
        return card

    def _fill(self, log: _Log, key: str, card: _Card) -> None:
        """Show *card* and wait for the person."""
        try:
            approved, why = self._ask(_described(card.question), lambda: key not in log.open)
        except Exception:
            _logger.exception("copilot question could not be shown in the web")
            approved, why = False, "Its approval request could not be shown."
        if approved and not _approvable(card.question):
            approved, why = False, _NOT_PASSED_ON
        if approved:
            # Its next question comes without a hook, and is about the same.
            self._approved[_call_id(card.question)] = card.question["permissionRequest"]
        card.why_not = why
        card.approved = approved

    def _refuse(self, log: _Log, questions: list[str]) -> None:
        """End the turn, or the sub-agent, whose question is on the screen."""
        if log.have_ended(questions[:1]):
            return  # answered in the terminal; what is open now is another one
        cards = dict(self._cards)
        bridge.send_copilot_pane_keys(self._relay._bridge_dir, _REFUSE)
        refused = _in_time(lambda: log.have_ended(questions[:1]))
        if refused:
            time.sleep(_SETTLE_S)
            log.read()
        else:
            bridge.inject_interrupt(self._relay._bridge_dir)
            _in_time(lambda: log.have_ended(questions))
        if self._plan and log.stopped_at > self._plan.approved_at:
            self._plan.why_not = "Another call was not approved, and that ended the turn."
        for key, card in cards.items():
            if refused and key in log.open:
                continue  # another agent's, which goes on
            why, stopped = card.why_not, log.did_not_run(key)
            if card.approved:
                why = "You approved it, but another call was not approved, and that ends the turn."
            if card.approved is None or (stopped and not why):
                continue  # its card closes, or the person knows
            name, why = _name(card.question), why or "You refused it."
            self._tell(
                f"GitHub Copilot did not run a call ({name}). {why} {_GO_ON}"
                if stopped
                else f"It is not known whether GitHub Copilot ran a call ({name}). {why} "
                "Look at its terminal."
            )

    def _approve(self, log: _Log, questions: list[str]) -> None:
        """Press "Yes" for the first of *questions*, which a person approved one and all."""
        front = questions[0]
        from omnigent._fork.copilot_native_pane import _marks_yes

        question, card = log.open[front], self._cards[front]

        # A call can still ask for its path, or for a URL, long after its hook.
        quiet_s = math.inf if _kind(question) in ("path", "url") else _QUIET_S

        def may_go() -> bool:
            return self._no_other_can_ask(log, _call_id(question), quiet_s)

        def unchanged() -> bool:
            log.read()
            return log.in_order() == questions

        why = self._press_first_row(
            _marks_yes,
            _shown_as(question),
            _shows(question),
            may_go,
            unchanged,
            lambda: log.have_ended([front]),
        )
        if why and self._is_overdue(front, why):
            card.approved, card.why_not = False, why

    def _accept(self, log: _Log, plan: _Plan) -> None:
        def begun() -> bool:
            # The end of its call comes only after a hook, which waits for the key.
            return log.mode_changed_at > plan.approved_at or bool(log.calls.get(plan.call_id))

        def ended() -> bool:
            log.read()
            return begun() or plan.call_id in log.calls or log.stopped_at > plan.approved_at

        if ended():
            self._plan = None
            if not begun():
                self._tell(
                    f"GitHub Copilot did not carry out the plan that you approved. {plan.why_not} "
                    "Write that GitHub Copilot should show the plan again."
                )
            return
        pane = bridge.capture_copilot_pane(self._relay._bridge_dir) or ""
        if not (_asks(pane) and _PLAN_MENU in _compact(pane)):
            self._due = None  # still on its way
            return
        why = self._press_first_row(
            lambda pane: _ACCEPT_PLAN.match(_compact(pane.rpartition("❯")[2])) is not None,
            "",
            (lambda _text, _paged: True, lambda _text, _paged: True),
            lambda: self._no_other_can_ask(log, plan.call_id),
            lambda: not ended() and not log.open,
            ended,
        )
        if why and self._is_overdue(plan.call_id, why):
            plan.why_not = why
            bridge.send_copilot_pane_keys(self._relay._bridge_dir, _REFUSE)
            if not _in_time(ended):
                self._plan = None
                self._tell(
                    f"GitHub Copilot's plan is still open. {why} Answer it in its terminal."
                )

    def _is_overdue(self, what: str, why: str) -> bool:
        """Whether the key for *what* waits too long, always for the same reason."""
        if not self._due or self._due[0] != (what, why):
            self._due = ((what, why), time.monotonic())
        limit_s = _OTHER_CALLS_S if why == _OTHER_CALL else _KEY_S
        return time.monotonic() - self._due[1] >= limit_s

    def _no_other_can_ask(self, log: _Log, call_id: str, quiet_s: float = math.inf) -> bool:
        # An approved plan waits behind every question, and a key may meet it.
        approved = {call_id, *([self._plan.call_id] if self._plan else [])}
        bridge_dir = self._relay._bridge_dir
        return _no_other_call_can_ask(bridge_dir, log.path, approved, self._on_a_card, quiet_s)

    def _press_first_row(
        self,
        marked: Callable[[str], bool],
        subject: str,
        looks: tuple[_Look, _Look],
        may_go: Callable[[], bool],
        unchanged: Callable[[], bool],
        done: Callable[[], bool],
    ) -> str | None:
        """Press ``1`` if Copilot marks the right row in the question on *subject*.

        :param marked: Whether that row is the marked one on a screen.
        :param looks: What a screen shows of the call of *subject*; see :func:`_shows`.
        :param may_go: Whether no other call can ask before the key arrives.
        :param unchanged: Whether the log still shows what was approved, and nothing else.
        :param done: Whether the log shows an answer to the question.
        :returns: Why the answer did not arrive, ``None`` when it did.
        """
        bridge_dir = self._relay._bridge_dir
        starts, shows = looks

        def shown() -> str | None:
            """Return the screen while it shows this question."""
            pane = bridge.capture_copilot_pane(bridge_dir) or ""
            return _compact(pane) if marked(pane) and _asks(pane) and unchanged() else None

        def readable() -> bool:
            text = shown()
            # A paged screen may show any part, and a resize would jump back to the start.
            if text is None or self._paged == subject:
                return text is not None
            return starts(text, False) or shows(text, False)

        with _room_to_read(bridge_dir, readable):
            text = shown()
            if text and _MORE_TO_VIEW.search(text):
                self._paged = subject if starts(text, self._paged == subject) else ""
                bridge.send_copilot_pane_keys(bridge_dir, *_PAGES)
            elif text and shows(text, self._paged == subject):
                # First the hold, then the look: an earlier hook's answer is in the record.
                with contextlib.suppress(OSError), _no_hook_answers(bridge_dir):
                    if not may_go():
                        return _OTHER_CALL
                    if shown() and _is_announced(bridge_dir, KEY_GOES_IN):
                        if self._approved_unseen(self._log):
                            return _OTHER_CALL  # the next look tells whether the last key did it
                        bridge.send_copilot_pane_keys(bridge_dir, _FIRST_ROW)
                        self._lands_until = time.time() + _KEY_LANDS_S
                        if _in_time(done):
                            return None
            return _NOT_READ

    def _approved_unseen(self, log: _Log) -> list[str]:
        """The new questions that a key in the terminal approved, and nobody on a card."""
        return [
            key
            for key, (question, record) in log.ended.items()
            if key not in self._seen
            and (key not in self._cards or self._cards[key].approved is not True)
            and record["data"].get("decisionSource") == "human_response"
            and _result(record).startswith("approved")
            and self._approved.get(_call_id(question)) != question["permissionRequest"]
        ]

    def _stop_unseen(self, log: _Log) -> None:
        """Stop a call that nobody approved on a card, when the last key can have approved it.

        A person can answer the question on the screen just before the key, which then meets one
        that came in this moment. That one can have a card by then, without an answer.
        """
        for key in self._approved_unseen(log):
            question, record = log.ended[key]
            if _written_at(record) <= self._lands_until:
                self._seen.add(key)
                bridge.inject_interrupt(self._relay._bridge_dir)
                self._tell(
                    "Somebody answered in GitHub Copilot's terminal while your approval was on "
                    f"its way, so a call ran without your answer on a card ({_name(question)}). "
                    "The turn was stopped at once. Check whether that call did anything."
                )
                return

    def _tell_what_autopilot_refused(self, log: _Log) -> None:
        for key in log.ended.keys() - self._seen:
            self._seen.add(key)
            question, record = log.ended[key]
            name = _name(question)
            if _result(record) != _NOBODY_TO_ASK or name in self._told:
                continue
            self._told.add(name)
            # A tool that only reads has no hook that could ask for the approval.
            how = (
                "enter /autopilot off in its terminal, then write that GitHub Copilot should"
                if question["permissionRequest"].get("kind") == "read"
                else "write that GitHub Copilot should"
            )
            self._tell(
                f"GitHub Copilot did not run a call ({name}). The call needs your approval, "
                f"but in Autopilot GitHub Copilot does not ask for it. To allow it, {how} try "
                "again. You then get an approval card."
            )


def _call_id(question: dict[str, Any]) -> str:
    return str(question["permissionRequest"].get("toolCallId"))
