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
# A "!" at an empty composer also switches to shell mode, which the status line names
# "Shell" or, in older releases, "shell".
_SHELL_MODE = re.compile(r"(?:^|· )[Ss]hell(?: ·|\s{2}|$)")


def _last_lines(pane: str, count: int) -> list[str]:
    return [line.strip() for line in pane.splitlines() if line.strip()][-count:]


def _turn_open(pane: str) -> bool:
    return any(_INTERRUPT_HINT in line for line in _last_lines(pane, 1))


def _in_shell_mode(pane: str) -> bool:
    return any(_SHELL_MODE.search(line) for line in _last_lines(pane, 1))


def _composer_on_screen(pane: str) -> bool:
    """Return whether keys reach the composer: its lower edge stands on the status line.

    The edge is a block line or, in terminals with fewer colors, a plain rule.
    """
    lines = _last_lines(pane, 2)
    if len(lines) < 2 or any(hint in lines[1] for hint in _QUESTION_HINTS):
        return False
    return "╹▀▀▀" in lines[0] or set(lines[0]) == {"─"}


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
    def wait_for_composer(socket_path: str, tmux_target: str) -> bool:
        """Return whether a question held the screen; raise when it stays."""
        deadline = time.monotonic() + module._TMUX_READY_TIMEOUT_S
        waited = False
        while not _composer_on_screen(module._capture_pane(socket_path, tmux_target)):
            if time.monotonic() >= deadline:
                raise RuntimeError(
                    "Your message was not sent: Copilot waits for an answer in its terminal. "
                    "Answer there, then send the message again."
                )
            waited = True
            time.sleep(module._POLL_INTERVAL_S)
        return waited

    def leave_shell_mode(socket_path: str, tmux_target: str) -> None:
        """Leave the mode in which the message would run as a command past the policies."""
        deadline = time.monotonic() + module._TMUX_READY_TIMEOUT_S
        while _in_shell_mode(module._capture_pane(socket_path, tmux_target)):
            if time.monotonic() >= deadline:
                raise RuntimeError(
                    "Your message was not sent: Copilot's terminal is in shell mode. "
                    "Leave that mode there, then send the message again."
                )
            # Backspace leaves the mode once the composer is empty; each round clears a line.
            for key in ("C-a", "C-k", "BSpace"):
                run_tmux(socket_path, "send-keys", "-t", tmux_target, key)
            time.sleep(module._POLL_INTERVAL_S)

    @functools.wraps(original)
    def run_tmux(socket_path: str, *args: str) -> None:
        content = getattr(_delivery, "content", None)
        if content is not None and args[0] in ("send-keys", "paste-buffer"):
            tmux_target = args[args.index("-t") + 1]
            waited = wait_for_composer(socket_path, tmux_target)
            if args[0] == "paste-buffer":
                # Here and not before the typing: a question can hide the mode until now.
                leave_shell_mode(socket_path, tmux_target)
            if args[-1] == "Enter" and _in_shell_mode(
                module._capture_pane(socket_path, tmux_target)
            ):
                # A "!" came just before the paste. The mode ends only with an empty composer,
                # so nothing of the message stays for a later one.
                leave_shell_mode(socket_path, tmux_target)
                raise RuntimeError(
                    "Your message was not sent: shell mode was opened in Copilot's terminal "
                    "while it was typed. Send the message again."
                )
            if waited and args[-1] == "Enter":
                # The question may have taken the paste; the composer must show it.
                needle = module._submit_needle(content)
                if not needle or needle not in module._capture_pane(socket_path, tmux_target):
                    raise RuntimeError(
                        "Your message was not sent: Copilot asked a question while it was "
                        "typed. Send the message again."
                    )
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
        "never type a message into a question, where Enter approves a command, or into shell mode",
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
