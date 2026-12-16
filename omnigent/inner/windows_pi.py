"""Windows hooks for the Pi executor: shim argv, gateway auth runner, helper quoting."""

from __future__ import annotations

import functools
import os
import shutil
import stat
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from omnigent.native.shell import shell_join

from .pi_windows import windows_pi_spawn_argv
from .pi_windows_auth import fetch_shell_command_token_windows


def pi_spawn_argv(pi_path: str, env: Mapping[str, str], namespace: Mapping[str, Any]) -> list[str]:
    """Windows Pi shim argv, reading the platform flag and ``which`` from *namespace*.

    :param namespace: The ``pi_executor`` globals, so tests that patch its
        ``IS_WINDOWS`` or ``shutil`` keep switching this behaviour.
    """
    return windows_pi_spawn_argv(
        pi_path,
        env,
        windows=bool(namespace.get("IS_WINDOWS", False)),
        which=namespace["shutil"].which,
    )


def gateway_api_key(auth_client: object) -> str:
    """Render the ``apiKey`` shell command that runs the gateway auth client."""
    return "!" + shell_join(["node", str(auth_client)])


def wrap_fetch_shell_command_token(module: Any, original: Any) -> Any:
    """Run the gateway auth helper without ``sh``/``killpg`` when on Windows."""

    async def _fetch_shell_command_token(command: str, *, timeout_s: float | None = None) -> str:
        if not module.IS_WINDOWS:
            return await original(command, timeout_s=timeout_s)
        return await fetch_shell_command_token_windows(
            command,
            timeout_s=module._GATEWAY_AUTH_TIMEOUT_S if timeout_s is None else timeout_s,
            error_type=module._GatewayAuthError,
            timeout_error_type=module._GatewayAuthTimeout,
        )

    _fetch_shell_command_token.__doc__ = getattr(original, "__doc__", None)
    return _fetch_shell_command_token


def wrap_read_bytes_refusing_links(module: Any, original: Any) -> Any:
    """Refuse a symlinked Pi resource file where ``O_NOFOLLOW`` cannot, as the reader promises.

    Without ``O_NOFOLLOW`` the check is an ``lstat`` before the open, not atomic with it.
    """

    @functools.wraps(original)
    def _read_bytes(
        path: Path, limit: int, *args: Any, follow_symlinks: bool = False, **kwargs: Any
    ) -> bytes | None:
        if not follow_symlinks and getattr(module.os, "O_NOFOLLOW", None) is None:
            try:
                info = os.lstat(path)
            except FileNotFoundError:
                return None
            except OSError as exc:
                module._logger.warning("Skipping Pi resource file %s: %s", path, exc)
                return None
            if stat.S_ISLNK(info.st_mode):
                module._logger.warning(
                    "Skipping Pi resource file %s: symlinks are not followed", path
                )
                return None
        return original(path, limit, *args, follow_symlinks=follow_symlinks, **kwargs)

    return _read_bytes


def wrap_pi_dist_dir_resolver(original: Any) -> Any:
    """Locate Pi's ``dist/`` from the npm ``pi.CMD`` shim by following it to the package script.

    The shim is a batch file, so its path has no ``dist`` parent; the package script
    under ``node_modules`` does.
    """

    def _resolve_pi_dist_dir(executable: str) -> Any:
        argv = windows_pi_spawn_argv(executable, os.environ, windows=True, which=shutil.which)
        return original(argv[-1])

    return _resolve_pi_dist_dir
