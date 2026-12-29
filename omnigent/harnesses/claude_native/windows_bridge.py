"""Windows seams for the Claude native bridge.

The bridge calls these helpers once per site so its upstream-owned code stays
free of Windows mechanics.
"""

from __future__ import annotations

import functools
import os
import secrets
import subprocess
from collections.abc import Callable
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

from omnigent.harnesses.claude_native.windows_hooks import windows_hook_settings
from omnigent.host.windows_sockets import set_listener_reuse_option
from omnigent.inner import windows_private_path
from omnigent.inner.claude_sdk_key_file import _WindowsOwnerAcl
from omnigent.native import mux as native_mux
from omnigent.windows_paths import long_path
from omnigent.windows_reparse import is_link_or_reparse

__all__ = [
    "BridgeHTTPServer",
    "hook_settings",
    "is_subagent_transcript_path",
    "keep_directory_private",
    "load_buffer_args",
    "long_path",
    "run_mux",
    "wrap_claude_pane_state",
]


def _protect_content(folder: Path) -> None:
    """Make everything below the closed *folder* owner-only, each folder before its content.

    A link, a junction and a file with a second name are left: their rights count elsewhere too.
    """
    for entry in folder.iterdir():
        try:
            directory = entry.is_dir()
            if is_link_or_reparse(entry) or (not directory and entry.lstat().st_nlink > 1):
                continue
            windows_private_path.protect_private_path(entry, directory=directory)
            # Until it was closed, another account could turn an open folder into a junction.
            if directory and not is_link_or_reparse(entry):
                _protect_content(entry)
        except OSError:
            # A running session removes files too.
            if os.path.lexists(entry):
                raise


def keep_directory_private(path: Path, *, content: bool) -> None:
    """Make the existing directory *path* owner-only, whoever made it.

    An own folder keeps its content: running sessions live in it. A folder of another
    account, or of this user's account before a move to another domain, is moved aside
    and replaced by an empty one.

    :param path: Existing directory, e.g. ``omnigent-<id>`` in the temp folder.
    :param content: Whether what is in an own folder becomes owner-only too, as another account
        may have put it there. Not for a folder that holds all sessions: that takes minutes.
    :raises OSError: When *path* is a link or junction, or cannot be made private.
    :raises RuntimeError: When nothing on its drive can be made private.
    """
    if is_link_or_reparse(path):
        raise OSError(f"{path} is a link or junction")
    acl = _WindowsOwnerAcl()
    try:
        acl.verify(path, directory=True)
        return
    except OSError:
        if windows_private_path.owned_by_this_user(path):
            if content:
                # Closed, but not verified: when the content fails, the next start tries again.
                windows_private_path.protect_private_path(path, directory=True, finished=False)
                _protect_content(path)
            windows_private_path.protect_private_path(path, directory=True, pass_on=content)
            return
    # Proven private before the other folder moves: a volume without ACLs fails here.
    fresh = path.with_name(f"{path.name}.new-{secrets.token_hex(4)}")
    acl.create_directory(fresh)
    try:
        acl.verify(fresh, directory=True)
    except OSError as exc:
        fresh.rmdir()
        raise RuntimeError(
            f"The session was not started: {path} is on a drive that keeps no access rights "
            f"({exc}), so other accounts could read your sessions. Set TEMP to a folder on an "
            "NTFS drive."
        ) from exc
    try:
        path.rename(path.with_name(f"{path.name}.old-{secrets.token_hex(4)}"))
        fresh.rename(path)
    except OSError:
        fresh.rmdir()
        raise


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
