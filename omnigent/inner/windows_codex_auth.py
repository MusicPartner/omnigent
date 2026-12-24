"""Windows-runnable auth commands for Codex provider overrides.

Upstream builds POSIX shell text (``printf``, ``sh -c``) that Codex cannot run on
Windows. These wrappers keep the upstream text on POSIX and, on Windows, emit a
Python-based argv Codex starts directly.
"""

from __future__ import annotations

import functools
import json
import sys
from collections.abc import Callable
from typing import Any

from omnigent import _platform
from omnigent.windows_exec import path_only_cmd_argv

from .model_credential import static_printf_secret
from .windows_static_key import env_var_name


def auth_command_argv(auth_command: str) -> list[str]:
    """Return the argv that runs an upstream auth command on Windows.

    A ``printf %s <key>`` static-key command (or ``"$VAR"`` reference) becomes a
    Python one-liner and anything else runs under ``cmd``.
    """
    env_var = env_var_name(auth_command)
    if env_var is not None:
        reader = f"import os, sys; sys.stdout.write(os.environ.get({env_var!r}, ''))"
        return [sys.executable, "-I", "-c", reader]
    key = static_printf_secret(auth_command)
    if key is not None:
        return [sys.executable, "-I", "-c", f"import sys; sys.stdout.write({key!r})"]
    return path_only_cmd_argv(auth_command)


def wrap_provider_codex_config_overrides(
    original: Callable[..., list[str]],
) -> Callable[..., list[str]]:
    """Replace the ``sh -c`` auth command in the provider override with a Windows one."""

    @functools.wraps(original)
    def provider_codex_config_overrides(**kwargs: Any) -> list[str]:
        overrides = original(**kwargs)
        if not _platform.IS_WINDOWS:
            return overrides
        auth_command = kwargs["auth_command"]
        posix_auth = f'command="sh",args=["-c",{json.dumps(auth_command)}]'
        command, *args = auth_command_argv(auth_command)
        windows_auth = f"command={json.dumps(command)},args={json.dumps(args)}"
        return [override.replace(posix_auth, windows_auth) for override in overrides]

    return provider_codex_config_overrides
