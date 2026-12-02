"""Windows seams for the Claude native bridge.

The bridge calls these helpers once per site so its upstream-owned code stays
free of Windows mechanics.
"""

from __future__ import annotations

import subprocess
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

from omnigent.harnesses.claude_native.windows_hooks import windows_hook_settings
from omnigent.host.windows_sockets import set_listener_reuse_option
from omnigent.native import mux as native_mux

__all__ = [
    "BridgeHTTPServer",
    "hook_settings",
    "is_subagent_transcript_path",
    "load_buffer_args",
    "mux_exit_status",
    "run_mux",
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


def run_mux(windows: bool, cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[Any]:
    """Run a ``tmux``-shaped command against the host's terminal multiplexer.

    :param windows: Whether the terminal runs on native Windows (psmux).
    :param cmd: Command whose first element is ``tmux``.
    :param kwargs: Forwarded to :func:`subprocess.run`; text output defaults to
        lossy UTF-8 so multiplexer output never fails on a locale codec.
    """
    kwargs.setdefault("encoding", "utf-8")
    kwargs.setdefault("errors", "replace")
    return subprocess.run([native_mux.terminal_mux_program(windows=windows), *cmd[1:]], **kwargs)


def load_buffer_args(
    buffer_name: str, paste_path: str, tmux_target: str, windows: bool
) -> tuple[str, ...]:
    """Return ``load-buffer`` arguments for the host's multiplexer."""
    return native_mux.terminal_mux_load_buffer_args(
        buffer_name, paste_path, tmux_target, windows=windows
    )


def mux_exit_status(raw_status: str | None, windows: bool) -> str | None:
    """Return only an exit status the multiplexer actually reported."""
    return native_mux.terminal_mux_exit_status(raw_status, windows=windows)


def is_subagent_transcript_path(transcript_path: object) -> bool:
    """Return whether a backslash (Windows) transcript path is a subagent's."""
    return (
        isinstance(transcript_path, str)
        and "\\" in transcript_path
        and "/subagents/" in transcript_path.replace("\\", "/")
    )
