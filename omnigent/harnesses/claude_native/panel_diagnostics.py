"""Log the screen when something keeps occupying Claude Code's input box (fork feature).

The readiness wait raises ``ClaudeTerminalDialog`` when a surface it cannot dismiss
occupies the composer, but only the error text reaches the log, so an intermittent
startup surface cannot be identified afterwards. This logs the last lines of the pane.
"""

from __future__ import annotations

import functools
import logging
from collections.abc import Callable
from typing import Any

logger = logging.getLogger(__name__)

# Text of the readiness wait's refusal; a plain ``ClaudeTerminalDialog`` carries no surface.
_COVERED_INPUT = "input box is occupied by"
_MAX_LINES = 40
_MAX_LINE_CHARS = 200


def screen_excerpt(pane: str) -> str:
    """Return the last non-empty pane lines, each shortened, for a log record."""
    lines = [line.rstrip()[:_MAX_LINE_CHARS] for line in pane.splitlines() if line.strip()]
    return "\n".join(lines[-_MAX_LINES:])


def wrap_wait_for_prompt_ready(original: Callable[..., None], module: Any) -> Callable[..., None]:
    """Log the covering screen before re-raising the readiness failure."""

    @functools.wraps(original)
    def _wait_for_claude_prompt_ready(
        socket_path: str, tmux_target: str, *args: Any, **kwargs: Any
    ) -> None:
        try:
            return original(socket_path, tmux_target, *args, **kwargs)
        except module.ClaudeTerminalDialog as error:
            # Other dialogs (launcher prompts, trust) already name themselves in the error.
            if _COVERED_INPUT not in str(error):
                raise
            pane = module._capture_pane(socket_path, tmux_target)
            logger.warning(
                "claude-native: screen occupying the input box:\n%s", screen_excerpt(pane)
            )
            raise

    return _wait_for_claude_prompt_ready
