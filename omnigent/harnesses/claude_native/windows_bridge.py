"""Windows seams for the Claude native bridge.

The bridge calls these helpers once per site so its upstream-owned code stays
free of Windows mechanics.
"""

from __future__ import annotations

import contextlib
import functools
import subprocess
from collections.abc import Callable, Iterator
from contextvars import ContextVar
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
    "prepare_prompt_for_injection",
    "run_mux",
    "workspace_trust_allowed",
    "wrap_allow_workspace_trust",
    "wrap_capture_pane",
    "wrap_claude_pane_state",
    "wrap_reclaim_and_wait_for_prompt",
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
    return subprocess.run([program, *cmd[1:]], **kwargs)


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


# Set by the deliveries that may answer the trust dialog: messages and slash commands.
_TRUST_ALLOWED: ContextVar[bool] = ContextVar("claude_workspace_trust_allowed", default=False)
# The bridge directory whose first readiness wait is running, else ``None``.
_TRUST_ANSWERING: ContextVar[Path | None] = ContextVar(
    "claude_workspace_trust_answering", default=None
)


@contextlib.contextmanager
def workspace_trust_allowed() -> Iterator[None]:
    """On Windows, let a first readiness wait inside this block answer the workspace-trust dialog.

    Elsewhere the trust upstream pre-accepts in ``~/.claude.json`` holds; its reclaim runs as is.
    """
    from omnigent.harnesses.claude_native import bridge

    token = _TRUST_ALLOWED.set(bool(bridge.IS_WINDOWS))
    try:
        yield
    finally:
        _TRUST_ALLOWED.reset(token)


def wrap_allow_workspace_trust(original: Callable[..., Any]) -> Callable[..., Any]:
    """Run *original* (a slash-command delivery) inside :func:`workspace_trust_allowed`."""

    @functools.wraps(original)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        with workspace_trust_allowed():
            return original(*args, **kwargs)

    return wrapper


def wrap_capture_pane(original: Callable[..., str], bridge: Any) -> Callable[..., str]:
    """Answer the trust dialog from captures taken during a first readiness wait.

    An answered dialog reads as an empty capture, so the readiness gate polls
    again instead of judging the closing dialog. A live approval wait is left to
    the gate's pending-prompt guard, with no keystroke sent.
    """

    @functools.wraps(original)
    def _capture_pane(socket_path: str, tmux_target: str, *args: Any, **kwargs: Any) -> str:
        pane = original(socket_path, tmux_target, *args, **kwargs)
        bridge_dir = _TRUST_ANSWERING.get()
        if bridge_dir is None or WORKSPACE_TRUST_HINT not in pane:
            return pane
        if bridge._has_approval_wait(bridge_dir):
            return pane
        if accept_workspace_trust_prompt(pane, socket_path, tmux_target):
            return ""
        return pane

    return _capture_pane


def wrap_reclaim_and_wait_for_prompt(
    original: Callable[..., None], bridge: Any
) -> Callable[..., None]:
    """Make the first readiness wait of a trust-allowed delivery answer the trust dialog.

    Until the prompt-ready marker exists, a message or slash command only waits
    for the prompt (no reclaim: no person has used the composer yet), then
    records the marker. Every other wait runs the upstream reclaim.
    """

    @functools.wraps(original)
    def _reclaim_and_wait_for_prompt(
        bridge_dir: Path,
        socket_path: str,
        tmux_target: str,
        *,
        timeout_s: float,
        ready_timeout_s: float | None,
    ) -> None:
        ready_marker = bridge_dir / PROMPT_READY_FILE
        if not _TRUST_ALLOWED.get() or ready_marker.exists():
            original(
                bridge_dir,
                socket_path,
                tmux_target,
                timeout_s=timeout_s,
                ready_timeout_s=ready_timeout_s,
            )
            return
        bridge.delivery_diagnostics.set_stage("waiting_for_prompt")
        token = _TRUST_ANSWERING.set(bridge_dir)
        try:
            if ready_timeout_s is None:
                bridge._wait_for_claude_prompt_ready(
                    socket_path, tmux_target, timeout_s=timeout_s, bridge_dir=bridge_dir
                )
            else:
                bridge._wait_for_claude_prompt_ready(
                    socket_path,
                    tmux_target,
                    timeout_s=ready_timeout_s,
                    bridge_dir=bridge_dir,
                    extend_for_slow_boot=False,
                )
        finally:
            _TRUST_ANSWERING.reset(token)
        try:
            ready_marker.touch(exist_ok=True)
        except OSError:
            bridge._logger.debug("Could not record Claude prompt readiness", exc_info=True)

    return _reclaim_and_wait_for_prompt


def prepare_prompt_for_injection(
    bridge_dir: Path,
    socket_path: str,
    tmux_target: str,
    *,
    timeout_s: float,
) -> None:
    """On Windows, wait for a terminal's first prompt and answer the trust dialog."""
    from omnigent.harnesses.claude_native import bridge

    if not bridge.IS_WINDOWS or (bridge_dir / PROMPT_READY_FILE).exists():
        return
    with workspace_trust_allowed():
        bridge._reclaim_and_wait_for_prompt(
            bridge_dir, socket_path, tmux_target, timeout_s=timeout_s, ready_timeout_s=None
        )
