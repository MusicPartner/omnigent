"""Windows hooks for the Pi executor: shim argv, gateway auth runner, helper quoting."""

from __future__ import annotations

from collections.abc import Mapping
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
