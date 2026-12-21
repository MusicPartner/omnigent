"""Windows token minting for the Copilot model provider; refusal of the Databricks gateway."""

from __future__ import annotations

import functools
import os
import shlex
from collections.abc import Callable
from typing import Any

from omnigent._platform import IS_WINDOWS

from .pi_windows_auth import run_auth_command_windows

GATEWAY_UNSUPPORTED = (
    "Copilot through the Databricks AI Gateway is not supported on Windows; "
    "sign in to GitHub Copilot or use a project connection"
)
_ENV_GATEWAY = "HARNESS_COPILOT_GATEWAY"


def wrap_resolve_gateway_config(original: Callable[[], Any]) -> Callable[[], Any]:
    """Fail a Windows session that requests the gateway rather than run it on GitHub silently."""

    @functools.wraps(original)
    def resolve() -> Any:
        if IS_WINDOWS and os.environ.get(_ENV_GATEWAY, "").strip().lower() in ("1", "true", "yes"):
            raise RuntimeError(GATEWAY_UNSUPPORTED)
        return original()

    return resolve


def static_key(command: str) -> str | None:
    """The key in a static-key command (``printf %s <key>``), or ``None`` for any other command.

    A stock Windows host has no ``printf`` for the shell to run, so the key is read
    from the command instead.
    """
    try:
        words = shlex.split(command)
    except ValueError:
        return None
    return words[2] if len(words) == 3 and words[:2] == ["printf", "%s"] else None


def wrap_mint_gateway_token(module: Any, original: Callable[..., Any]) -> Callable[..., Any]:
    """Mint the provider bearer without ``sh`` or ``killpg`` on Windows.

    A static key is returned as is. Any other command runs through the platform
    shell and its whole process tree is killed on timeout or cancel.

    :param module: ``copilot_executor``, for the timeout and message defaults.
    """

    @functools.wraps(original)
    async def mint(command: str, **kwargs: Any) -> str:
        if not IS_WINDOWS:
            return await original(command, **kwargs)
        source = kwargs.get("source", module._DATABRICKS_TOKEN_SOURCE)
        fix = kwargs.get("fix", module._DATABRICKS_TOKEN_FIX)
        token = static_key(command)
        if token is None:
            try:
                returncode, stdout = await run_auth_command_windows(
                    command, timeout_s=module._GATEWAY_AUTH_TIMEOUT_S
                )
            except TimeoutError:
                raise RuntimeError(f"{source} token command timed out") from None
            token = stdout.strip() if returncode == 0 else ""
        if not token:
            raise RuntimeError(f"{source} token command returned no token; {fix}")
        return token

    return mint


def wrap_default_provider(original: Callable[..., Any]) -> Callable[..., Any]:
    """Report no Databricks default provider on Windows, so implicit selection stays on GitHub."""

    @functools.wraps(original)
    def provider(*args: Any, **kwargs: Any) -> Any:
        return None if IS_WINDOWS else original(*args, **kwargs)

    return provider
