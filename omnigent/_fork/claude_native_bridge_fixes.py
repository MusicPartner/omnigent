"""Fixes to Claude native on every platform: turn marks, turn status, panel diagnostics."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from omnigent._fork.patches import Patch, register

_BRIDGE = "omnigent.harnesses.claude_native.bridge"


def _turn_mark(original: Callable[..., Any], module: Any) -> Any:
    from omnigent._fork import claude_native_turn_end

    return claude_native_turn_end.wrap_paste_and_submit(original, module)


def _program_status(original: Callable[..., Any], module: Any) -> Any:
    from omnigent._fork import claude_native_turn_end

    return claude_native_turn_end.wrap_program_status_poller(original, module)


def _wait_for_prompt_ready(original: Callable[..., Any], module: Any) -> Any:
    from omnigent.harnesses.claude_native.panel_diagnostics import wrap_wait_for_prompt_ready

    return wrap_wait_for_prompt_ready(original, module)


register(
    Patch(
        _BRIDGE,
        "_paste_and_submit",
        _turn_mark,
        "be73060ba5fdf60b",
        "hold idle reports until the transcript shows the delivered prompt",
    )
)
register(
    Patch(
        _BRIDGE,
        "_wait_for_claude_prompt_ready",
        _wait_for_prompt_ready,
        "771fa71d41abbdcc",
        "log the screen when a panel keeps covering the input box",
    )
)
register(
    Patch(
        "omnigent.harnesses.claude_native.program_status",
        "ClaudeProgramStatusPoller.__init__",
        _program_status,
        "0b8f665167145be0",
        "read working as done while Claude's status file says only a background shell runs",
    )
)
