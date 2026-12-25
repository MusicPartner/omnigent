"""Stop and mid-turn messages of the native Copilot terminal, on every platform.

The pane tells whether a turn is open: the CLI shows "ctrl+c interrupt" exactly while Ctrl+C
stops something. Its event log closes a turn between two model calls of one answer, and does
not exist before the first message.
"""

from __future__ import annotations

import functools
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from omnigent._fork.patches import Patch, register, replaces_upstream

_BRIDGE = "omnigent.harnesses.copilot_native.bridge"
_INTERRUPT_HINT = "ctrl+c interrupt"
_EXIT_HINT = "ctrl+c again to exit"
# Replaces "/ commands" in the footer while the composer holds a draft.
_DRAFT_FOOTER = "@ files/sessions"
_FOOTER_LINES = 3
_STOP_CONFIRM_S = 2.0
_SETTLE_SLICE_S = 5.0
_COMPOSER_MAX_LINES = 10


def _turn_open(pane: str, module: Any) -> bool:
    """Return whether *pane* shows a running turn; chat text above an idle footer is none."""
    footer = [line for line in pane.splitlines() if line.strip()][-_FOOTER_LINES:]
    return _INTERRUPT_HINT in pane and not any(module._COMPOSER_NEEDLE in line for line in footer)


@replaces_upstream
def _stop_turn(original: Callable[..., Any], module: Any) -> Any:
    lock = threading.Lock()
    interrupted_pane: dict[tuple[str, str], str] = {}

    @functools.wraps(original)
    def inject_interrupt(
        bridge_dir: Path, *, timeout_s: float = module._TMUX_READY_TIMEOUT_S
    ) -> None:
        """Stop the open turn with one Ctrl+C; a second one at an idle composer quits the CLI."""
        info = module._wait_for_tmux_info(bridge_dir, timeout_s=timeout_s)
        terminal = (info["socket_path"], info["tmux_target"])
        with lock:
            pane = module._capture_pane(*terminal)
            if not pane:
                raise RuntimeError("the copilot terminal cannot be read; nothing was stopped")
            # An unchanged pane means the CLI has not read the previous Ctrl+C yet.
            if (
                not _turn_open(pane, module)
                or _EXIT_HINT in pane
                or pane == interrupted_pane.get(terminal)
            ):
                return
            module._run_tmux(terminal[0], "send-keys", "-t", terminal[1], "C-c")
            interrupted_pane[terminal] = pane
            deadline = time.monotonic() + _STOP_CONFIRM_S
            while time.monotonic() < deadline:
                time.sleep(module._POLL_INTERVAL_S)
                if not _turn_open(module._capture_pane(*terminal), module):
                    return

    return inject_interrupt


def _settle_unless_busy(original: Callable[..., Any], module: Any) -> Any:
    @functools.wraps(original)
    def settle_pane(socket_path: str, tmux_target: str, *, timeout_s: float) -> None:
        # Sliced, so a turn that opens during the wait ends it too: its spinner never settles.
        deadline = time.monotonic() + timeout_s
        while (started := time.monotonic()) < deadline:
            if _turn_open(module._capture_pane(socket_path, tmux_target), module):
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
        return "" if len(content.splitlines()) > _COMPOSER_MAX_LINES else original(content)

    return submit_needle


def _ready_when_busy_or_drafting(original: Callable[..., Any], module: Any) -> Any:
    @functools.wraps(original)
    def wait_for_ready(bridge_dir: Path, **options: Any) -> bool:
        pane = module.capture_copilot_pane(bridge_dir) or ""
        if _DRAFT_FOOTER in pane or _turn_open(pane, module):
            return True
        return original(bridge_dir, **options)

    return wait_for_ready


register(
    Patch(
        _BRIDGE,
        "inject_interrupt",
        _stop_turn,
        "77bd9f08910b783e",
        "stop a turn with one Ctrl+C, only while one is open; the CLI ignores a single Escape",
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
        _ready_when_busy_or_drafting,
        "1196c9e740e0f439",
        "a composer with a draft or an open turn has started, though '/ commands' is hidden",
    )
)
