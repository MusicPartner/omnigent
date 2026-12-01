"""Windows variant of Pi's gateway-auth helper command runner."""

from __future__ import annotations

import asyncio

from ._proc import kill_tree, spawn_kwargs
from .async_utils import run_sync_on_thread


async def fetch_shell_command_token_windows(
    command: str,
    *,
    timeout_s: float,
    error_type: type[OSError],
    timeout_error_type: type[OSError] | None = None,
) -> str:
    """
    Resolve a token from a helper command on Windows, with a deadline.

    Mirrors the POSIX runner in ``pi_executor`` but spawns through the platform
    shell and tears the whole process tree down with :func:`kill_tree`, since
    Windows has no process groups to ``killpg``.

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
    process = await asyncio.create_subprocess_shell(
        command,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        **spawn_kwargs(),
    )
    try:
        try:
            stdout, _ = await asyncio.wait_for(process.communicate(), timeout_s)
        except (TimeoutError, asyncio.CancelledError):
            # Children may still hold stdout open after the helper shell exits.
            await run_sync_on_thread(kill_tree, process)
            await process.communicate()
            raise
        if process.returncode != 0:
            raise error_type("Pi gateway auth command failed")
        token = stdout.decode().strip()
        if not token:
            raise error_type("Pi gateway auth command returned an empty token")
        return token
    except TimeoutError:
        raise (timeout_error_type or error_type)("Pi gateway auth command timed out") from None
