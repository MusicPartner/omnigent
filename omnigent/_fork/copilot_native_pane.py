"""Stop, message delivery and readiness of the native Copilot terminal, on every platform.

The pane tells what the CLI does now: its status line, right under the composer, shows
"ctrl+c interrupt" exactly while Ctrl+C stops something. The event log closes a turn between
two model calls of one answer, and does not exist before the first message.
"""

from __future__ import annotations

import contextlib
import functools
import re
import secrets
import threading
import time
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from omnigent._fork.copilot_modes import GOAL_REFUSAL, is_goal, prompt_head
from omnigent._fork.copilot_native_hook_watch import refusal
from omnigent._fork.copilot_native_open_calls import (
    LIST_IS_OPEN,
    announced,
    no_question_can_come,
)
from omnigent._fork.copilot_native_queue import (
    Terminal,
    list_is_open,
    queued_messages,
    send_into_turn,
)
from omnigent._fork.copilot_native_state import PLAIN_TEXT_MARK
from omnigent._fork.patches import Patch, register, replaces_upstream

_BRIDGE = "omnigent.harnesses.copilot_native.bridge"
_INTERRUPT_HINT = "ctrl+c interrupt"
# A narrow terminal breaks the line inside this hint, at the border of the question. "Clear"
# stands there while the question's own text field holds text.
_QUESTION_HINT = re.compile(r"esc[\s│┃]+(?:to[\s│┃]+)?(?:cancel|clear)")
_TRUST_TITLE = "Confirm folder trust"
# The marked row of a question when it is "Yes" and no word more, whatever a newer Copilot
# offers. Only this line: the sidebar can stand beside the rows, and a low screen cuts them.
_YES_ROW = re.compile(r"❯ 1\. Yes[ \t│┃]*$", re.MULTILINE)
_STOP_CONFIRM_S = 2.0
_TURN_OPENS_S = 5.0
# What Copilot shows while it starts; text typed then is lost.
_LOADING = "loading"
_COMPOSER_MAX_LINES = 10
# What the composer shows of a longer paste.
_COLLAPSED = re.compile(r"\[Paste\s+#\d+\s+-\s+\d+\s+lines\]")
# Stop runs in the runner and typing in the harness process; this file joins them.
_STOP_FILE = "stop"
# From the box with the command, or from the agent's own words, down to the key hints.
_QUESTION_LINES = 20
_CALL_ENDS = "tool.execution_complete"
# "!" runs a shell command that no hook reports, and "&" hands the prompt to GitHub's cloud
# agent. Copilot ignores blanks in front of both, but not the mark; the paste drops controls.
_NOT_FOR_THE_MODEL = re.compile(r"[\s\x00-\x1f]*[!&]")
# A "!" typed at an empty composer opens a mode in which any text runs as such a command.
# Backspace at the start of the text ends it and changes nothing else, in every other mode too.
# A question can open after any look, and Enter would be its "yes". No question takes Ctrl+Q:
# it submits the composer, and during a turn it queues the message.
_SUBMIT = ("C-Home", "BSpace", "C-q")
_CLEAR_LINE = ("C-End", "C-a", "C-k", "BSpace")
# In this mode of Copilot's vim keys a paste is lost. No question takes the "i" that ends it.
_VIM_NORMAL = "-- NORMAL --"
_COMPOSER_S = 10.0
_SUBMIT_TRIES = 6
# How often a message is typed while questions keep taking it, and while it is lost unseen.
_TYPING_TRIES = 6
_UNSEEN_TRIES = 2
_VIM_TRIES = 3
_QUEUE_CLOSES_S = 5.0
# How long a slow screen may still show what a key has closed.
_SCREEN_S = 1.5
_QUESTION_BOX = re.compile(r"^(?:[^│┃\n]*[│┃])?╭", re.MULTILINE)
# The end of the question's box, and what a person's own status line adds.
_MOST_LINES_UNDER_A_HINT = 10
# The border of Copilot's sidebar; where it scrolls, a part is drawn heavy.
_BORDER = re.compile("[│┃]")
# The composer's edges start in the first column, or right behind that border. What a person
# types stands further in. In terminals with fewer colors both edges are plain rules.
_BLOCK_EDGE = re.compile(r"(?:[^│┃]*[│┃])?(╹▀{3,})")
_PLAIN_EDGE = re.compile(r"(?:[^│┃]*[│┃])?(─{3,})")


def _last_lines(pane: str, count: int) -> list[str]:
    return [line.strip() for line in pane.splitlines() if line.strip()][-count:]


# So much of a longer message must be on the screen to tell it from what a person typed.
_ENOUGH_CHARS = 20


def _holds(composer: _Composer, content: str, needle: str) -> bool:
    """Whether the composer shows *content*; of a long paragraph it shows only the end.

    :param needle: A part that identifies *content*, for text that Copilot shows changed.
    """
    if len(content.splitlines()) > _COMPOSER_MAX_LINES:
        return _COLLAPSED.fullmatch(composer.text or "") is not None
    text = composer.screen if composer.text is None else composer.text
    shown, whole, part = (
        "".join(each.replace(PLAIN_TEXT_MARK, "").split()) for each in (text, content, needle)
    )
    return (
        shown == whole
        or (len(shown) >= _ENOUGH_CHARS and shown in whole)
        or (bool(part) and part in shown)
    )


_ASKED_WHILE_TYPED = (
    "Your message was not sent: GitHub Copilot asked a question while it was typed. "
    "Send the message again."
)


class _PasteLostError(RuntimeError):
    """Nothing of the message is in the composer, so it can be typed again.

    :param asked: Whether a question was seen that took it.
    """

    def __init__(self, message: str, *, asked: bool) -> None:
        super().__init__(message)
        self.asked = asked


@dataclass(frozen=True)
class _Composer:
    """The composer on a screen.

    :param text: What it holds; ``None`` when the screen shows it in an unknown form.
    :param status: Copilot's own status line, under it; ``""`` when the terminal is too low.
    :param has_the_keys: Whether keys reach it, and not the sidebar.
    """

    screen: str
    text: str | None
    status: str
    has_the_keys: bool


def _composer(pane: str) -> _Composer | None:
    """Return the composer of *pane*, or ``None`` while a question or a picker replaces it.

    Its lower edge is the landmark: a person's own status line can add lines under
    Copilot's, also an input box of its own, and the sidebar can stand beside all of them.
    So of the boxes at the end of the screen, the highest one is Copilot's.
    """
    lines = [line.rstrip() for line in pane.splitlines() if line.strip()]
    found: _Composer | None = None
    depth = column = 0
    for pattern, read in ((_BLOCK_EDGE, _block_text), (_PLAIN_EDGE, _plain_text)):
        for index in reversed(range(len(lines) - 1)):
            edge = pattern.fullmatch(lines[index])
            if edge is None:
                continue
            main, has_the_keys = lines, True
            if edge.start(1):
                # The sidebar shows its key hints in the last line while it has the keys.
                hints, *behind = _BORDER.split(lines[-1], maxsplit=1)
                has_the_keys = not (behind and hints.strip())
                main = [_BORDER.split(line, maxsplit=1)[-1] for line in lines]
            status, *_ = under = main[index + 1 :]
            # A higher box starts in the same column; the chat is indented.
            if found and not (
                edge.start(1) == column and depth < len(under) <= _MOST_LINES_UNDER_A_HINT + 1
            ):
                continue
            if status.startswith("╭") or _QUESTION_HINT.search("\n".join(under)):
                if found:
                    continue
                return None
            composer = _Composer(pane, read(main[:index]), status.strip(), has_the_keys)
            # A person's own status line can hold a rule and stand under a question, whose
            # first answer is yes. So a rule alone is no composer.
            if composer.text is not None or pattern is _BLOCK_EDGE:
                found, depth, column = composer, len(under), edge.start(1)
    return found or _cut_composer(pane, lines)


def _cut_composer(pane: str, lines: list[str]) -> _Composer | None:
    """Return a composer whose end queued messages have pushed off a low screen."""
    text: list[str] = []
    for line in reversed(lines):
        if line.startswith("╻▄"):
            shown = "\n".join(reversed(text)).strip()
            return _Composer(pane, shown, status="", has_the_keys=True) if text else None
        if line.startswith("┃"):
            text.append(line[1:].strip())
        elif text or not _BLOCK_EDGE.fullmatch(line):
            return None
    return None


def _block_text(above: list[str]) -> str | None:
    text: list[str] = []
    for line in reversed(above):
        if line.startswith("╻▄"):
            return "\n".join(reversed(text)).strip()
        if not line.startswith("┃"):
            break
        text.append(line[1:].strip())
    return None


def _plain_text(above: list[str]) -> str | None:
    text: list[str] = []
    for line in reversed(above):
        if re.fullmatch("─{3,}", line):
            # The first line starts with the mark of the mode: "!" in shell mode.
            if text and text[-1].startswith(("❯", "!")):
                text[-1] = text[-1][1:]
                return "\n".join(line.strip() for line in reversed(text)).strip()
            break
        text.append(line)
    return None


def _typed(pane: str) -> str | None:
    """Return what the composer holds, ``"?"`` when nobody can tell or it lacks the keys."""
    composer = _composer(pane)
    if composer is None:
        return None
    return composer.text if composer.text is not None and composer.has_the_keys else "?"


def _turn_open(pane: str) -> bool:
    composer = _composer(pane)
    if composer and not composer.status:
        # Messages wait only while a turn is open.
        return queued_messages(pane) > 0
    status = composer.status if composer else "".join(_last_lines(pane, 1))
    return _INTERRUPT_HINT in status


def _marks_yes(pane: str) -> bool:
    """Whether the row that Enter takes is a plain "Yes". A chat above can only quote one."""
    return _YES_ROW.match(pane, max(0, pane.rfind("❯"))) is not None


def _asks_for_trust(pane: str, module: Any) -> bool:
    """Whether *pane* shows the folder trust question; its sentence can wrap or be cut off."""
    text = re.sub(r"[\s│┃]+", "", pane)
    return any(
        "".join(part.split()) in text for part in (_TRUST_TITLE, module._TRUST_PROMPT_NEEDLE)
    )


def _shows_the_queue(pane: str) -> bool:
    return not _QUESTION_HINT.search(pane) and _composer(pane) is None and list_is_open(pane)


def _question_open(pane: str, module: Any) -> bool:
    """Return whether a question that a key can cancel holds the screen.

    Not the folder trust question: cancelling that one quits the CLI.
    """
    hints = [hint.start() for hint in _QUESTION_HINT.finditer(pane)]
    if not hints or _composer(pane):
        return False
    if len(_last_lines(pane[hints[-1] :], len(pane))) > _MOST_LINES_UNDER_A_HINT:
        return False
    boxes = [box.start() for box in _QUESTION_BOX.finditer(pane, 0, hints[-1])]
    if not boxes:
        return not _asks_for_trust(pane, module)
    # Its title begins the box; in the box of another question it is only quoted.
    question = re.sub(r"[\s│┃─╭╮]+", "", pane[boxes[-1] :])
    quoted = question.removeprefix("".join(_TRUST_TITLE.split()))
    return quoted == question and "".join(module._TRUST_PROMPT_NEEDLE.split()) not in question


def _stoppable(pane: str, module: Any) -> bool:
    return _turn_open(pane) or _question_open(pane, module)


def _last_stop(bridge_dir: Path) -> str:
    try:
        return (bridge_dir / _STOP_FILE).read_text(encoding="utf-8")
    except OSError:
        return ""


def _last_records(bridge_dir: Path, *kinds: str) -> list[dict[str, Any]]:
    """Return the main agent's last two records of *kinds* in Copilot's log, the newest first."""
    from omnigent._fork.copilot_native_review import _log_tail
    from omnigent._fork.copilot_native_turns import _read_launch

    launch = _read_launch(bridge_dir)
    log = _log_tail(Path(launch.events_file), *kinds) if launch else ()
    return [record for record in log if not record.get("agentId")][:2]


def _turn_has_ended(bridge_dir: Path) -> bool:
    """Whether Copilot's log has the end of the turn, which the screen shows later."""
    kinds = ("assistant.turn_start", "assistant.message", "assistant.turn_end", "abort")
    last = _last_records(bridge_dir, *kinds)
    if any(record["type"] == "abort" for record in last):
        return True
    return [record["type"] for record in last] == [
        "assistant.turn_end",
        "assistant.message",
    ] and not last[1]["data"].get("toolRequests")


@replaces_upstream
def _stop_turn(original: Callable[..., Any], module: Any) -> Any:
    lock = threading.Lock()
    unanswered: dict[tuple[str, str], str] = {}

    def question_on(pane: str) -> list[str]:
        """Return what tells the question on *pane* from the next one, nothing without one."""
        box = pane.rpartition("╭")[2]
        return _last_lines(box, _QUESTION_LINES) if _question_open(pane, module) else []

    @functools.wraps(original)
    def inject_interrupt(
        bridge_dir: Path, *, timeout_s: float = module._TMUX_READY_TIMEOUT_S
    ) -> None:
        """Stop the open turn with one Ctrl+C; a second one at an idle composer quits the CLI."""
        # Before the look at the pane, so a message being typed cannot slip through.
        with contextlib.suppress(OSError):
            (bridge_dir / _STOP_FILE).write_text(secrets.token_hex(8), encoding="utf-8")
        info = module._wait_for_tmux_info(bridge_dir, timeout_s=timeout_s)
        terminal = (info["socket_path"], info["tmux_target"])
        with lock:
            pane = module._capture_pane(*terminal)
            # Ctrl+C only closes the list of queued messages; a message on its way does that.
            closes_until = time.monotonic() + _QUEUE_CLOSES_S
            while _shows_the_queue(pane) and time.monotonic() < closes_until:
                time.sleep(module._POLL_INTERVAL_S)
                pane = module._capture_pane(*terminal)
            if _shows_the_queue(pane):
                module._run_tmux(terminal[0], "send-keys", "-t", terminal[1], "Escape")
                time.sleep(module._POLL_INTERVAL_S)
                pane = module._capture_pane(*terminal)
            if not pane:
                raise RuntimeError("the copilot terminal cannot be read; nothing was stopped")
            if not _stoppable(pane, module) and (composer := _composer(pane)):
                if not composer.status:
                    raise RuntimeError(
                        "nothing was stopped, because GitHub Copilot's terminal is too low to "
                        "show whether it works. Make the terminal higher, then stop again"
                    )
            # An unchanged pane means the CLI has not read the previous Ctrl+C yet.
            if not _stoppable(pane, module) or pane == unanswered.get(terminal):
                return
            calls = _last_records(bridge_dir, _CALL_ENDS)
            module._run_tmux(terminal[0], "send-keys", "-t", terminal[1], "C-c")
            unanswered[terminal] = pane
            asked, goes_on, drafted_at = question_on(pane), 0, 0.0
            deadline = time.monotonic() + _STOP_CONFIRM_S
            while time.monotonic() < deadline:
                time.sleep(module._POLL_INTERVAL_S)
                pane = module._capture_pane(*terminal)
                if not _stoppable(pane, module):
                    del unanswered[terminal]
                    return
                # Ctrl+C on the agent's own question cancels only that, also when it stands
                # hidden behind another one. A second look and the log, because a turn can
                # just have ended.
                other = question_on(pane)
                again = asked and (
                    _turn_open(pane)
                    or other != asked
                    or _last_records(bridge_dir, _CALL_ENDS) != calls
                )
                goes_on = goes_on + 1 if again else 0
                # At a composer that has just gone idle Ctrl+C removes the draft. So with one
                # the turn must go on for longer than the screen can lag behind its end.
                if not (again and _typed(pane)):
                    drafted_at = 0.0
                elif not drafted_at:
                    drafted_at = time.monotonic()
                    deadline = max(deadline, drafted_at + _SCREEN_S + _STOP_CONFIRM_S)
                if drafted_at and time.monotonic() - drafted_at < _SCREEN_S:
                    continue
                if goes_on >= 2 and not _turn_has_ended(bridge_dir):
                    calls = _last_records(bridge_dir, _CALL_ENDS)
                    module._run_tmux(terminal[0], "send-keys", "-t", terminal[1], "C-c")
                    unanswered[terminal], asked, goes_on, drafted_at = pane, other, 0, 0.0
                    deadline = time.monotonic() + _STOP_CONFIRM_S

    return inject_interrupt


# The text the current thread is typing into a composer.
_delivery = threading.local()
# Held by whoever types into a session's terminal.
_typing: defaultdict[Path, threading.RLock] = defaultdict(threading.RLock)
# The last Stop before a message began to wait for the composer.
_stop_before_wait: dict[Path, str] = {}


def _mark_delivery(original: Callable[..., Any], module: Any) -> Any:
    @functools.wraps(original)
    def inject_user_message(
        bridge_dir: Path, *, content: str, opens_turn: bool = True, **options: Any
    ) -> None:
        if reason := refusal(bridge_dir):
            raise RuntimeError(f"Your message was not sent: {reason}")
        stop_before = _stop_before_wait.pop(bridge_dir, None)
        if stop_before is None:
            stop_before = _last_stop(bridge_dir)

        if prompt_head(content).startswith("/autopilot"):
            raise RuntimeError(
                "Your message was not sent: /autopilot asks a question that only GitHub Copilot's "
                "terminal shows. Type it there, or choose Autopilot for a new session."
            )
        if is_goal(prompt_head(content)):
            raise RuntimeError(
                f"{GOAL_REFUSAL} You can also type it in GitHub Copilot's terminal."
            )
        if _NOT_FOR_THE_MODEL.match(content):
            content = PLAIN_TEXT_MARK + content
        _delivery.content, _delivery.bridge_dir = content, bridge_dir
        try:
            # An earlier message can still be on its way through the list of queued ones.
            if not _typing[bridge_dir].acquire(timeout=module._TMUX_READY_TIMEOUT_S):
                raise RuntimeError(
                    "Your message was not sent: GitHub Copilot's terminal is busy with an earlier "
                    "message. Look there, then send the message again."
                )
            try:
                for tried in range(1, _TYPING_TRIES + 1):
                    try:
                        original(bridge_dir, content=content, **options)
                        break
                    except _PasteLostError as lost:
                        if tried >= (_TYPING_TRIES if lost.asked else _UNSEEN_TRIES):
                            raise
            finally:
                _typing[bridge_dir].release()
        finally:
            del _delivery.content
        if not opens_turn:
            return
        # A Stop during the typing found no turn to stop: end this one as it opens. Not
        # sending would leave a queued message to the runner, which starts it again.
        deadline = time.monotonic() + _TURN_OPENS_S
        while time.monotonic() < deadline:
            if _stoppable(module.capture_copilot_pane(bridge_dir) or "", module):
                if _last_stop(bridge_dir) == stop_before:
                    return
                with contextlib.suppress(RuntimeError):
                    module.inject_interrupt(bridge_dir)
            time.sleep(module._POLL_INTERVAL_S)

    return inject_user_message


def _type_only_into_the_composer(original: Callable[..., Any], module: Any) -> Any:
    def not_sent(reason: str) -> RuntimeError:
        return RuntimeError(f"Your message was not sent: {reason}, then send the message again.")

    def wait_for_composer(socket_path: str, tmux_target: str) -> tuple[_Composer, bool]:
        """Return the composer, and whether something else held the screen; raise when it stays."""
        deadline = time.monotonic() + module._TMUX_READY_TIMEOUT_S
        questioned = False
        while True:
            pane = module._capture_pane(socket_path, tmux_target)
            composer = _composer(pane)
            if composer and composer.has_the_keys:
                return composer, questioned
            if time.monotonic() >= deadline:
                if composer:
                    raise not_sent(
                        "GitHub Copilot's sidebar is selected. Press the Right arrow in its "
                        "terminal"
                    )
                if not pane.strip():
                    raise not_sent(
                        "GitHub Copilot's terminal could not be read. Check that it still runs"
                    )
                if _QUESTION_HINT.search(pane):
                    raise not_sent(
                        "GitHub Copilot waits for an answer in its terminal. Answer there"
                    )
                if _shows_the_queue(pane):
                    raise not_sent(
                        "GitHub Copilot's terminal shows its list of queued messages. Close it "
                        "with Esc"
                    )
                raise not_sent("GitHub Copilot's terminal shows no input box. Check it")
            if composer:
                original(socket_path, "send-keys", "-t", tmux_target, "Right")
            elif _shows_the_queue(pane):
                close_the_queue(socket_path, tmux_target)
            else:
                questioned = questioned or bool(pane.strip())
            time.sleep(module._POLL_INTERVAL_S)

    def close_the_queue(socket_path: str, tmux_target: str) -> None:
        """Close the list that a person left open, unless a question could take the key as no."""
        bridge_dir = _delivery.bridge_dir
        with announced(bridge_dir, LIST_IS_OPEN):
            pane = module._capture_pane(socket_path, tmux_target)
            if _shows_the_queue(pane) and no_question_can_come(bridge_dir, 0.0):
                original(socket_path, "send-keys", "-t", tmux_target, "Escape")
                time.sleep(_SCREEN_S)

    def leave_vim_normal(socket_path: str, tmux_target: str) -> None:
        """Take a message where a person left Copilot's vim keys in the normal mode."""
        for _ in range(_VIM_TRIES):
            again_at = time.monotonic() + _SCREEN_S
            sent = False
            while time.monotonic() < again_at:
                composer = wait_for_composer(socket_path, tmux_target)[0]
                if not composer.status.startswith(_VIM_NORMAL):
                    return
                if not sent:
                    original(socket_path, "send-keys", "-t", tmux_target, "i")
                    sent = True
                time.sleep(module._POLL_INTERVAL_S)
        raise not_sent("GitHub Copilot's vim keys are in the normal mode. Press i in its terminal")

    def clear_composer(socket_path: str, tmux_target: str) -> None:
        """Remove every line that a person, or a message that was not sent, left behind."""
        deadline = time.monotonic() + _COMPOSER_S
        while (text := wait_for_composer(socket_path, tmux_target)[0].text) != "":
            if text and time.monotonic() >= deadline:
                raise not_sent("Delete the text in GitHub Copilot's input box")
            keys = _CLEAR_LINE * _COMPOSER_MAX_LINES
            original(socket_path, "send-keys", "-t", tmux_target, *keys)
            time.sleep(module._POLL_INTERVAL_S)
            if text is None:
                return  # nothing on the screen tells when it is empty

    def wait_for_paste(socket_path: str, tmux_target: str) -> tuple[_Composer, bool]:
        """Return as ``wait_for_composer`` does; raise when the message is not in the composer."""
        deadline = time.monotonic() + _COMPOSER_S
        questioned = False
        while True:
            composer, asked = wait_for_composer(socket_path, tmux_target)
            questioned = questioned or asked
            if composer.text != "":
                return composer, questioned
            if questioned:
                raise _PasteLostError(_ASKED_WHILE_TYPED, asked=True)
            if time.monotonic() >= deadline:
                reason = "GitHub Copilot's input box did not accept it. Check its terminal"
                raise _PasteLostError(str(not_sent(reason)), asked=False)
            time.sleep(module._POLL_INTERVAL_S)

    def submit(socket_path: str, tmux_target: str, composer: _Composer, content: str) -> None:
        """Submit the composer, again when a question took the keys."""
        for _ in range(_SUBMIT_TRIES):
            if submitted(socket_path, tmux_target, composer, content):
                break
        else:
            raise not_sent("GitHub Copilot's input box still holds it. Check its terminal")
        if _turn_open(composer.screen) and not content.startswith("/"):
            from omnigent._fork.copilot_native_turns import watch_prompt_receipt

            bridge_dir = _delivery.bridge_dir
            terminal = Terminal(
                look=lambda: module._capture_pane(socket_path, tmux_target),
                press=lambda *keys: original(socket_path, "send-keys", "-t", tmux_target, *keys),
                typed=_typed,
                shows_the_list=_shows_the_queue,
                typing=_typing[bridge_dir],
                receipt=lambda prompt: watch_prompt_receipt(bridge_dir, prompt),
                idle=lambda pane: bool(
                    (visible := _composer(pane)) and visible.status and not _turn_open(pane)
                ),
            )
            pasted = module._paste_payload_bytes(content).decode("utf-8").replace("\r", "\n")
            send_into_turn(bridge_dir, terminal, composer.screen, pasted)

    def submitted(socket_path: str, tmux_target: str, composer: _Composer, content: str) -> bool:
        """Press the keys once; return whether the composer has let go of its text."""
        original(socket_path, "send-keys", "-t", tmux_target, *_SUBMIT)
        # In an empty composer the key opens the queue, so a slow screen gets its time.
        again_at = time.monotonic() + _SCREEN_S
        while True:
            pane = module._capture_pane(socket_path, tmux_target)
            if _shows_the_queue(pane):
                return True
            asked, after = False, _composer(pane)
            if after is None and content.startswith("/"):
                return True  # the command opened a page of its own
            if after is None or not after.has_the_keys:
                try:
                    after, asked = wait_for_composer(socket_path, tmux_target)
                except RuntimeError as error:
                    from omnigent.inner.executor import InjectionDeliveryAmbiguous

                    raise InjectionDeliveryAmbiguous(
                        "Your message may not have been sent: GitHub Copilot's terminal waits for "
                        "an answer or shows another page. Look there before you send it again."
                    ) from error
            if after.text is None or after.text != composer.text:
                return True
            if asked or time.monotonic() >= again_at:
                return False
            time.sleep(module._POLL_INTERVAL_S)

    @functools.wraps(original)
    def run_tmux(socket_path: str, *args: str) -> None:
        content = getattr(_delivery, "content", None)
        if content is not None and args[0] in ("send-keys", "paste-buffer"):
            tmux_target = args[args.index("-t") + 1]
            if args[0] == "paste-buffer":
                leave_vim_normal(socket_path, tmux_target)
                clear_composer(socket_path, tmux_target)
                original(socket_path, *args)
                # At once, so that a question which took the paste is still seen.
                _delivery.questioned = wait_for_paste(socket_path, tmux_target)[1]
                return
            if args[-1] != "Enter":
                wait_for_composer(socket_path, tmux_target)
            else:
                composer, questioned = wait_for_paste(socket_path, tmux_target)
                # The question may have taken the paste; the composer must show it.
                needle = module._submit_needle(content)
                if (questioned or _delivery.questioned) and not _holds(composer, content, needle):
                    raise RuntimeError(_ASKED_WHILE_TYPED)
                submit(socket_path, tmux_target, composer, content)
                return
        original(socket_path, *args)

    return run_tmux


def _takes_text(pane: str) -> bool:
    """Whether the composer is there and Copilot has loaded what it starts with."""
    composer = _composer(pane)
    return composer is not None and composer.has_the_keys and _LOADING not in pane.lower()


@replaces_upstream
def _settle_unless_busy(original: Callable[..., Any], module: Any) -> Any:
    @functools.wraps(original)
    def settle_pane(socket_path: str, tmux_target: str, *, timeout_s: float) -> None:
        # Upstream waits until nothing on the screen moves, which a start takes ten seconds
        # longer for. A chat that speaks of loading still has to stand still.
        deadline = time.monotonic() + timeout_s
        previous, still, ready = "", 0, 0
        while time.monotonic() < deadline:
            pane = module._capture_pane(socket_path, tmux_target)
            if _turn_open(pane):
                return
            still = still + 1 if pane and pane == previous else 0
            ready = ready + 1 if _takes_text(pane) else 0
            if module._SETTLE_STABLE_POLLS in (still, ready):
                return
            previous = pane
            time.sleep(module._POLL_INTERVAL_S)

    return settle_pane


def _needle_unless_collapsed(original: Callable[..., Any], module: Any) -> Any:  # noqa: ARG001
    @functools.wraps(original)
    def submit_needle(content: str) -> str:
        # The composer shows a longer paste as one placeholder, never as its text.
        if len(content.splitlines()) > _COMPOSER_MAX_LINES:
            return ""
        return original(content.removeprefix(PLAIN_TEXT_MARK))

    return submit_needle


@replaces_upstream
def _ready_with_a_composer(original: Callable[..., Any], module: Any) -> Any:
    @functools.wraps(original)
    def wait_for_ready(
        bridge_dir: Path,
        *,
        timeout_s: float = module._TMUX_READY_TIMEOUT_S,
        poll_interval_s: float = module._POLL_INTERVAL_S,
    ) -> bool:
        """Wait for the composer, answering folder trust once if it appears."""
        if refusal(bridge_dir):
            return False
        _stop_before_wait[bridge_dir] = _last_stop(bridge_dir)
        try:
            info = module._wait_for_tmux_info(bridge_dir, timeout_s=timeout_s)
        except RuntimeError:
            return False
        socket_path, tmux_target = info["socket_path"], info["tmux_target"]
        deadline = time.monotonic() + timeout_s
        trust_answered = False
        while True:
            pane = module._capture_pane(socket_path, tmux_target)
            if _composer(pane) is not None or module._COMPOSER_NEEDLE in pane:
                return True
            if time.monotonic() >= deadline:
                return False
            if not trust_answered and module._TRUST_PROMPT_NEEDLE in pane:
                module._run_tmux(socket_path, "send-keys", "-t", tmux_target, "Enter")
                trust_answered = True
            time.sleep(poll_interval_s)

    return wait_for_ready


register(
    Patch(
        _BRIDGE,
        "inject_interrupt",
        _stop_turn,
        "77bd9f08910b783e",
        "stop a turn or a question with one Ctrl+C; the CLI ignores a single Escape in a turn",
    )
)
register(
    Patch(
        _BRIDGE,
        "_settle_pane",
        _settle_unless_busy,
        "35c4303f72069488",
        "deliver a message during a turn at once, and at a start once the composer takes text; "
        "the screen keeps moving then",
    )
)
register(
    Patch(
        _BRIDGE,
        "inject_user_message",
        _mark_delivery,
        "26785a364678cd3b",
        "stop the turn of a message that was stopped while it was typed; "
        "send text that starts with ! or & to the model",
    )
)
register(
    Patch(
        _BRIDGE,
        "_run_tmux",
        _type_only_into_the_composer,
        "9b1022602ba0227f",
        "never answer a question with a message: submit with a key no question takes, then "
        "send it into the running turn; end shell mode before a message is submitted",
        layer=1,
    )
)
register(
    Patch(
        _BRIDGE,
        "_submit_needle",
        _needle_unless_collapsed,
        "19ac8c1fe20841a9",
        "do not wait for text the composer collapses",
    )
)
register(
    Patch(
        _BRIDGE,
        "wait_for_ready",
        _ready_with_a_composer,
        "1196c9e740e0f439",
        "a composer on screen has started; a draft or an open turn hides '/ commands'",
    )
)
