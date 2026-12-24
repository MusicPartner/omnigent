"""Auth commands that name an environment variable, read without a shell on Windows."""

from __future__ import annotations

import re

_PRINTF_ENV_VAR = re.compile(r'printf %s "\$([A-Za-z_][A-Za-z0-9_]*)"')


def env_var_name(command: str) -> str | None:
    """The variable in a ``printf %s "$VAR"`` command, else ``None``.

    cmd.exe does not expand ``$VAR``, and a ``printf`` found on PATH would print the
    literal text, so the variable is read from the environment instead.
    """
    match = _PRINTF_ENV_VAR.fullmatch(command)
    return match.group(1) if match else None
