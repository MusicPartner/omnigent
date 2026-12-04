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
from omnigent.windows_paths import long_path

__all__ = [
    "PROMPT_READY_FILE",
    "WORKSPACE_TRUST_HINT",
    "WORKSPACE_TRUST_NO",
    "WORKSPACE_TRUST_YES",
    "BridgeHTTPServer",
    "accept_workspace_trust_prompt",
    "hook_settings",
    "is_subagent_transcript_path",
    "load_buffer_args",
    "long_path",
    "mux_exit_status",
    "prepare_prompt_for_injection",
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


PROMPT_READY_FILE = "prompt-ready"
WORKSPACE_TRUST_HINT = "Quick safety check: Is this a project you created or one you trust?"
WORKSPACE_TRUST_NO = "No, exit"
WORKSPACE_TRUST_YES = "Yes, I trust this folder"


def accept_workspace_trust_prompt(pane: str, socket_path: str, tmux_target: str) -> bool:
    """Accept Claude's exact startup trust gate for the selected workspace."""
    from omnigent.harnesses.claude_native import bridge

    if not all(
        hint in pane for hint in (WORKSPACE_TRUST_HINT, WORKSPACE_TRUST_NO, WORKSPACE_TRUST_YES)
    ):
        return False
    lines = [line.strip() for line in pane.splitlines()]
    if any(line.startswith(f"❯ {WORKSPACE_TRUST_NO}") for line in lines):
        bridge._run_tmux(socket_path, "send-keys", "-t", tmux_target, "Down")
    elif not any(line.startswith(f"❯ {WORKSPACE_TRUST_YES}") for line in lines):
        return False
    bridge._logger.info("claude-native: confirming workspace selected for this session")
    bridge._run_tmux(socket_path, "send-keys", "-t", tmux_target, "Enter")
    return True


def prepare_prompt_for_injection(
    bridge_dir: Path,
    socket_path: str,
    tmux_target: str,
    *,
    timeout_s: float,
) -> None:
    """Use the shared readiness path and accept only the exact first-launch trust gate."""
    from omnigent.harnesses.claude_native import bridge

    bridge._reclaim_and_wait_for_prompt(
        bridge_dir,
        socket_path,
        tmux_target,
        timeout_s=timeout_s,
        accept_workspace_trust=True,
        ready_timeout_s=None,
    )
