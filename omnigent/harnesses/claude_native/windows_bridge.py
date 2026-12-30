"""Windows seams for the Claude native bridge.

The bridge calls these helpers once per site so its upstream-owned code stays
free of Windows mechanics.
"""

from __future__ import annotations

import functools
import subprocess
from collections.abc import Callable
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

from omnigent.harnesses.claude_native.windows_hooks import windows_hook_settings
from omnigent.host.windows_sockets import set_listener_reuse_option
from omnigent.native import mux as native_mux
from omnigent.windows_paths import long_path

__all__ = [
    "BridgeHTTPServer",
    "hook_settings",
    "is_subagent_transcript_path",
    "load_buffer_args",
    "long_path",
    "run_mux",
    "wrap_claude_pane_state",
]


class BridgeHTTPServer(ThreadingHTTPServer):
    """Relay server: upstream reuse on POSIX, exclusive bind on Windows."""

    allow_reuse_address = False

    def server_bind(self) -> None:
        set_listener_reuse_option(self.socket)
        super().server_bind()


def hook_settings(settings: dict[str, Any], *, python: str, bridge_dir: Path) -> dict[str, Any]:
    """Rewrite POSIX hook commands for native Windows (single post-pass)."""
    return windows_hook_settings(settings, python=python, bridge_dir=bridge_dir)


def run_mux(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[Any]:
    """Run a ``tmux``-shaped command against the host's terminal multiplexer.

    :param cmd: Command whose first element is ``tmux``.
    :param kwargs: Forwarded to :func:`subprocess.run`; text output defaults to
        lossy UTF-8 so multiplexer output never fails on a locale codec.
    """
    from omnigent.harnesses.claude_native import bridge

    kwargs.setdefault("encoding", "utf-8")
    kwargs.setdefault("errors", "replace")
    program = native_mux.terminal_mux_program(windows=bridge.IS_WINDOWS)
    return native_mux.run_reaching_mux(lambda: subprocess.run([program, *cmd[1:]], **kwargs))


def load_buffer_args(buffer_name: str, paste_path: str, tmux_target: str) -> tuple[str, ...]:
    """Return ``load-buffer`` arguments for the host's multiplexer."""
    from omnigent.harnesses.claude_native import bridge

    return native_mux.terminal_mux_load_buffer_args(
        buffer_name, paste_path, tmux_target, windows=bridge.IS_WINDOWS
    )


def wrap_claude_pane_state(original: Callable[..., Any], bridge: Any) -> Callable[..., Any]:
    """Drop the exit status psmux reports: a constant placeholder, not the child's code."""

    @functools.wraps(original)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        state = original(*args, **kwargs)
        if not bridge.IS_WINDOWS or state.exit_status is None:
            return state
        return state._replace(
            exit_status=native_mux.terminal_mux_exit_status(state.exit_status, windows=True)
        )

    return wrapper


def is_subagent_transcript_path(transcript_path: object) -> bool:
    """Return whether a backslash (Windows) transcript path is a subagent's."""
    return (
        isinstance(transcript_path, str)
        and "\\" in transcript_path
        and "/subagents/" in transcript_path.replace("\\", "/")
    )
