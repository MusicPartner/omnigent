"""Windows runner for gateway-auth helper commands (Pi and the Copilot model provider)."""

from __future__ import annotations

import asyncio
import os
import subprocess

from omnigent.windows_exec import NO_CWD_SEARCH

from ._proc import kill_tree, spawn_kwargs
from .async_utils import run_sync_on_thread

_CREATE_NO_WINDOW = int(getattr(subprocess, "CREATE_NO_WINDOW", 0))
# How long to wait for the pipe to close after the tree is killed.
_REAP_TIMEOUT_S = 3.0


async def run_auth_command_windows(command: str, *, timeout_s: float) -> tuple[int | None, str]:
    """
    Run a helper command on Windows with a deadline, killing its whole process tree on timeout.

    Mirrors the POSIX runners but spawns through the platform shell and tears the tree
    down with :func:`kill_tree`, since Windows has no process groups to ``killpg``.
    A cancel kills the tree and re-raises, so no helper is left running.

    :param command: Shell command line whose stdout is the token.
    :param timeout_s: Seconds to wait for the helper before killing its tree.
    :returns: The exit code and the decoded stdout.
    :raises TimeoutError: When the helper outlives *timeout_s*.
    """
    isolation = spawn_kwargs()
    process = await asyncio.create_subprocess_shell(
        command,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        # cmd would otherwise run a program of that name from the workspace first.
        env={**os.environ, NO_CWD_SEARCH: "1"},
        creationflags=isolation.get("creationflags", 0) | _CREATE_NO_WINDOW,
        start_new_session=isolation.get("start_new_session", False),
    )
    try:
        stdout, _ = await asyncio.wait_for(process.communicate(), timeout_s)
    except (TimeoutError, asyncio.CancelledError):
        await run_sync_on_thread(kill_tree, process)
        # A detached grandchild can keep stdout open after the shell exits: wait a
        # moment for the pipe, then drop it rather than hold the caller until the
        # grandchild ends.
        try:
            await asyncio.wait_for(process.communicate(), _REAP_TIMEOUT_S)
        except TimeoutError:
            process._transport.close()  # type: ignore[attr-defined]
        raise
    return process.returncode, stdout.decode()


async def fetch_shell_command_token_windows(
    command: str,
    *,
    timeout_s: float,
    error_type: type[OSError],
    timeout_error_type: type[OSError] | None = None,
) -> str:
    """
    Resolve a Pi gateway token from a helper command on Windows, with a deadline.

    :param command: Shell command line whose stdout is the token.
    :param timeout_s: Seconds to wait for the helper before killing its tree.
    :param error_type: Error raised for a failed, empty, or timed-out helper;
        its message is safe to show without redaction.
    :param timeout_error_type: Error raised instead of ``error_type`` when the
        helper times out, so callers can tell a slow helper from a failed one.
    :returns: The stripped token.
    :raises OSError: ``error_type`` when the helper fails, times out, or
        prints no token.
    """
    try:
        returncode, stdout = await run_auth_command_windows(command, timeout_s=timeout_s)
    except TimeoutError:
        raise (timeout_error_type or error_type)("Pi gateway auth command timed out") from None
    if returncode != 0:
        raise error_type("Pi gateway auth command failed")
    token = stdout.strip()
    if not token:
        raise error_type("Pi gateway auth command returned an empty token")
    return token
