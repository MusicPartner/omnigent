"""Native Copilot: leaving it with ``/exit`` ends the session normally.

The terminal keeps its pane after the program ends (see ``copilot_native_launch``), so the
exit status can be read. A crash, or a kill that Copilot cannot handle, still fails it.
"""

from __future__ import annotations

import dataclasses
import functools
import re
import subprocess
from collections.abc import Callable
from typing import Any

from omnigent._fork.copilot_native_subagents import cli_ended
from omnigent._fork.patches import Patch, register, replaces_upstream

_BRIDGE = "omnigent.harnesses.copilot_native.bridge"
# The line Copilot prints when it ends a session that has a message; numbered when there are
# several. On Linux and macOS it also ends itself this way, with status 0, on SIGTERM or SIGHUP.
_LEFT_BY_A_PERSON = re.compile(r"Resume {2,}(?:\d+\) )?copilot --resume=\S")


def _wrap_set_terminal_exit_publisher(
    original: Callable[..., None], _module: Any
) -> Callable[..., None]:
    @functools.wraps(original)
    def set_publisher(self: Any, publisher: Callable[[Any], None]) -> None:
        def publish(event: Any) -> None:
            if event.terminal_name == "copilot":
                cli_ended(event.session_id)
                if event.exit_status == 0 and _LEFT_BY_A_PERSON.search(event.last_output or ""):
                    # The runner settles an exit after a finished turn to idle, which this is.
                    event = dataclasses.replace(event, session_was_waiting=True)
            publisher(event)

        original(self, publish)

    return set_publisher


@replaces_upstream
def _pane_is_running(original: Callable[..., bool], module: Any) -> Callable[..., bool]:
    @functools.wraps(original)
    def session_alive(socket_path: str, tmux_target: str) -> bool:
        """Ask the pane, not upstream's ``has-session``: a kept pane outlives Copilot."""
        from omnigent.native.mux import mux_program

        try:
            # Through the bridge module, whose Windows patch reads the output as UTF-8.
            pane = module.subprocess.run(
                [
                    mux_program(),
                    "-S",
                    socket_path,
                    "list-panes",
                    "-t",
                    tmux_target,
                    "-F",
                    "#{pane_dead}",
                ],
                check=False,
                capture_output=True,
                text=True,
                timeout=module._TMUX_SEND_TIMEOUT_S,
            )
        except (subprocess.TimeoutExpired, OSError):
            return False
        return pane.returncode == 0 and pane.stdout.strip() != "1"

    return session_alive


register(
    Patch(
        "omnigent.runner.resource_registry",
        "SessionResourceRegistry.set_terminal_exit_publisher",
        _wrap_set_terminal_exit_publisher,
        "19b408f9bd5cde67",
        "/exit is a normal end, and a Copilot that died without a record ends its sub-agents",
    )
)
register(
    Patch(
        _BRIDGE,
        "_session_alive",
        _pane_is_running,
        "c2bafbe6b45c5a59",
        "a kept pane of an ended Copilot takes no message",
    )
)
