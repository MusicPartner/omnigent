"""Stop, message delivery and readiness of the native Copilot terminal, on every platform.

The pane tells what the CLI does now: its status line, always the last one, shows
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
from collections.abc import Callable
from pathlib import Path
from typing import Any

from omnigent._fork.copilot_native_state import PLAIN_TEXT_MARK
from omnigent._fork.patches import Patch, register, replaces_upstream

_BRIDGE = "omnigent.harnesses.copilot_native.bridge"
_INTERRUPT_HINT = "ctrl+c interrupt"
_QUESTION_HINTS = ("esc to cancel", "esc cancel")
_TRUST_TITLE = "Confirm folder trust"
_STOP_CONFIRM_S = 2.0
_TURN_OPENS_S = 5.0
_SETTLE_SLICE_S = 5.0
_COMPOSER_MAX_LINES = 10
# Stop runs in the runner and typing in the harness process; this file joins them.
_STOP_FILE = "stop"
# The CLI lists files while the last word is a mention, and that list takes the Enter.
_ENDS_WITH_MENTION = re.compile(r"[@#]\S*\s*\Z")
# "!" runs a shell command that no hook reports, and "&" hands the prompt to GitHub's cloud
# agent. Copilot ignores blanks in front of both, but not the mark; the paste drops controls.
_NOT_FOR_THE_MODEL = re.compile(r"[\s\x00-\x1f]*[!&]")
# A "!" typed at an empty composer opens a mode in which any text runs as such a command.
# Backspace at the start of the text ends it and changes nothing else, in every other mode too.
# Enter works there as well, but behind a backslash it is only a line break.
_SUBMIT = ("C-Home", "BSpace", "Enter")
_CLEAR_LINE = ("C-End", "C-a", "C-k", "BSpace")
_COMPOSER_S = 10.0
_SIDEBAR_EDGE = "│"


def _last_lines(pane: str, count: int) -> list[str]:
    return [line.strip() for line in pane.splitlines() if line.strip()][-count:]


def _main_lines(pane: str) -> list[str]:
    """Return the lines of *pane* without Copilot's sidebar, which also crosses the status line."""
    lines = [line for line in pane.splitlines() if line.strip()]
    if lines and _SIDEBAR_EDGE in lines[-1]:
        lines = [line.partition(_SIDEBAR_EDGE)[2] for line in lines]
    return [line.strip() for line in lines if line.strip()]


def _keys_in_sidebar(pane: str) -> bool:
    """Return whether keys go to the sidebar: its key hints stand in the status line then."""
    hints, edge, _ = "".join(_last_lines(pane, 1)).partition(_SIDEBAR_EDGE)
    return bool(edge and hints.strip())


def _turn_open(pane: str) -> bool:
    return any(_INTERRUPT_HINT in line for line in _last_lines(pane, 1))


def _composer_on_screen(pane: str) -> bool:
    """Return whether the composer is shown: its lower edge stands on the status line.

    The edge is a block line or, in terminals with fewer colors, a plain rule.
    """
    lines = _main_lines(pane)[-2:]
    if len(lines) < 2 or any(hint in lines[1] for hint in _QUESTION_HINTS):
        return False
    return "╹▀▀▀" in lines[0] or set(lines[0]) == {"─"}


def _draft(pane: str) -> str:
    """Return the text between the edges of the composer that *pane* shows."""
    text: list[str] = []
    for line in reversed(_main_lines(pane)[:-2]):
        if "▄▄▄" in line or set(line) == {"─"}:
            break
        text.append(line.lstrip("┃❯ "))
    return "\n".join(reversed(text)).strip()


def _question_open(pane: str, module: Any) -> bool:
    """Return whether a question that a key can cancel holds the screen.

    Not the folder trust question: cancelling that one quits the CLI.
    """
    if _composer_on_screen(pane) or not any(
        hint in line for line in _last_lines(pane, 3) for hint in _QUESTION_HINTS
    ):
        return False
    box = pane[max(pane.rfind("\n╭"), 0) :]
    return _TRUST_TITLE not in box and module._TRUST_PROMPT_NEEDLE not in box


def _stoppable(pane: str, module: Any) -> bool:
    return _turn_open(pane) or _question_open(pane, module)


def _last_stop(bridge_dir: Path) -> str:
    try:
        return (bridge_dir / _STOP_FILE).read_text(encoding="utf-8")
    except OSError:
        return ""


@replaces_upstream
def _stop_turn(original: Callable[..., Any], module: Any) -> Any:
    lock = threading.Lock()
    unanswered: dict[tuple[str, str], str] = {}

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
            if not pane:
                raise RuntimeError("the copilot terminal cannot be read; nothing was stopped")
            # An unchanged pane means the CLI has not read the previous Ctrl+C yet.
            if not _stoppable(pane, module) or pane == unanswered.get(terminal):
                return
            module._run_tmux(terminal[0], "send-keys", "-t", terminal[1], "C-c")
            unanswered[terminal] = pane
            deadline = time.monotonic() + _STOP_CONFIRM_S
            while time.monotonic() < deadline:
                time.sleep(module._POLL_INTERVAL_S)
                if not _stoppable(module._capture_pane(*terminal), module):
                    del unanswered[terminal]
                    return

    return inject_interrupt


# The text the current thread is typing into a composer.
_delivery = threading.local()
# The last Stop before a message began to wait for the composer.
_stop_before_wait: dict[Path, str] = {}


def _mark_delivery(original: Callable[..., Any], module: Any) -> Any:
    @functools.wraps(original)
    def inject_user_message(
        bridge_dir: Path, *, content: str, opens_turn: bool = True, **options: Any
    ) -> None:
        stop_before = _stop_before_wait.pop(bridge_dir, None)
        if stop_before is None:
            stop_before = _last_stop(bridge_dir)

        if _ENDS_WITH_MENTION.search(content):
            content = content.rstrip() + " "
        if _NOT_FOR_THE_MODEL.match(content):
            content = PLAIN_TEXT_MARK + content
        _delivery.content = content
        try:
            original(bridge_dir, content=content, **options)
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

    def wait_for_composer(socket_path: str, tmux_target: str) -> tuple[str, bool]:
        """Return the screen, and whether a question held it before; raise when it stays."""
        deadline = time.monotonic() + module._TMUX_READY_TIMEOUT_S
        questioned = False
        while True:
            pane = module._capture_pane(socket_path, tmux_target)
            shown = _composer_on_screen(pane)
            if shown and not _keys_in_sidebar(pane):
                return pane, questioned
            if time.monotonic() >= deadline:
                if shown:
                    raise not_sent("Copilot's sidebar has the keys. Press Right in its terminal")
                if pane.strip():
                    raise not_sent("Copilot waits for an answer in its terminal. Answer there")
                raise not_sent("Copilot's terminal could not be read. Check that it still runs")
            if shown:
                original(socket_path, "send-keys", "-t", tmux_target, "Right")
            else:
                questioned = questioned or bool(pane.strip())
            time.sleep(module._POLL_INTERVAL_S)

    def clear_composer(socket_path: str, tmux_target: str) -> None:
        """Remove every line that a person, or a message that was not sent, left behind."""
        deadline = time.monotonic() + _COMPOSER_S
        while _draft(wait_for_composer(socket_path, tmux_target)[0]):
            if time.monotonic() >= deadline:
                raise not_sent("the text in Copilot's composer could not be removed. Remove it")
            keys = _CLEAR_LINE * _COMPOSER_MAX_LINES
            original(socket_path, "send-keys", "-t", tmux_target, *keys)
            time.sleep(module._POLL_INTERVAL_S)

    def wait_for_paste(socket_path: str, tmux_target: str) -> tuple[str, bool]:
        """Return as ``wait_for_composer`` does; raise when no text arrives in the composer."""
        deadline = time.monotonic() + _COMPOSER_S
        questioned = False
        while True:
            pane, asked = wait_for_composer(socket_path, tmux_target)
            questioned = questioned or asked
            if _draft(pane) or questioned:
                return pane, questioned
            if time.monotonic() >= deadline:
                raise not_sent("Copilot's composer did not take it. Check its terminal")
            time.sleep(module._POLL_INTERVAL_S)

    @functools.wraps(original)
    def run_tmux(socket_path: str, *args: str) -> None:
        content = getattr(_delivery, "content", None)
        if content is not None and args[0] in ("send-keys", "paste-buffer"):
            tmux_target = args[args.index("-t") + 1]
            if args[0] == "paste-buffer":
                clear_composer(socket_path, tmux_target)
            elif args[-1] != "Enter":
                wait_for_composer(socket_path, tmux_target)
            else:
                pane, questioned = wait_for_paste(socket_path, tmux_target)
                # The question may have taken the paste; the composer must show it.
                needle = module._submit_needle(content)
                if questioned and (not needle or needle not in pane):
                    raise RuntimeError(
                        "Your message was not sent: Copilot asked a question while it was "
                        "typed. Send the message again."
                    )
                args = (*args[:-1], *_SUBMIT)
        original(socket_path, *args)

    return run_tmux


def _settle_unless_busy(original: Callable[..., Any], module: Any) -> Any:
    @functools.wraps(original)
    def settle_pane(socket_path: str, tmux_target: str, *, timeout_s: float) -> None:
        # Sliced, so a turn that opens during the wait ends it too: its spinner never settles.
        deadline = time.monotonic() + timeout_s
        while (started := time.monotonic()) < deadline:
            if _turn_open(module._capture_pane(socket_path, tmux_target)):
                return
            slice_s = min(_SETTLE_SLICE_S, deadline - started)
            original(socket_path, tmux_target, timeout_s=slice_s)
            if time.monotonic() - started < slice_s:
                return

    return settle_pane


def _needle_unless_collapsed(original: Callable[..., Any], module: Any) -> Any:  # noqa: ARG001
    @functools.wraps(original)
    def submit_needle(content: str) -> str:
        # The composer shows a longer paste as one placeholder, never as its text.
        if len(content.splitlines()) > _COMPOSER_MAX_LINES:
            return ""
        return original(content.removeprefix(PLAIN_TEXT_MARK))

    return submit_needle


def _ready_with_a_composer(original: Callable[..., Any], module: Any) -> Any:
    @functools.wraps(original)
    def wait_for_ready(bridge_dir: Path, **options: Any) -> bool:
        _stop_before_wait[bridge_dir] = _last_stop(bridge_dir)
        if _composer_on_screen(module.capture_copilot_pane(bridge_dir) or ""):
            return True
        return original(bridge_dir, **options)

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
        "deliver a message during a turn at once; the spinner keeps the pane moving",
    )
)
register(
    Patch(
        _BRIDGE,
        "inject_user_message",
        _mark_delivery,
        "26785a364678cd3b",
        "stop the turn of a message that was stopped while it was typed; end a mention; "
        "send text that starts with ! or & to the model",
    )
)
register(
    Patch(
        _BRIDGE,
        "_run_tmux",
        _type_only_into_the_composer,
        "9b1022602ba0227f",
        "never type a message into a question, where Enter approves a command; "
        "end shell mode before a message is submitted",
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
