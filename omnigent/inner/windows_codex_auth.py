"""Windows-runnable auth commands for Codex provider overrides.

Upstream builds POSIX shell text (``printf``, ``sh -c``, ``jq``) that Codex cannot
run on Windows. These wrappers keep the upstream text on POSIX and, on Windows,
emit a Python-based argv Codex starts directly.
"""

from __future__ import annotations

import functools
import json
import os
import re
import shlex
import sys
from collections.abc import Callable
from typing import Any

from omnigent import _platform

_PRINTF_PREFIX = "printf %s "
_PRINTF_ENV_VAR = re.compile(r'printf %s "\$([A-Za-z_][A-Za-z0-9_]*)"')


def auth_command_argv(auth_command: str) -> list[str]:
    """Return the argv that runs an upstream auth command on Windows.

    A ``printf %s <key>`` static-key command (or ``"$VAR"`` reference) becomes a
    Python one-liner and anything else runs under ``cmd``.
    """
    env_var = _PRINTF_ENV_VAR.fullmatch(auth_command)
    if env_var is not None:
        reader = f"import os, sys; sys.stdout.write(os.environ.get({env_var.group(1)!r}, ''))"
        return [sys.executable, "-I", "-c", reader]
    if auth_command.startswith(_PRINTF_PREFIX):
        try:
            tokens = shlex.split(auth_command)
        except ValueError:
            tokens = []
        if len(tokens) == 3:
            return [sys.executable, "-I", "-c", f"import sys; sys.stdout.write({tokens[2]!r})"]
    return [os.environ.get("COMSPEC") or "cmd.exe", "/c", auth_command]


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
