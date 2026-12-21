"""Static-key auth commands, recognised so Windows can answer them without a shell."""

from __future__ import annotations

import re
import shlex

_PRINTF_ENV_VAR = re.compile(r'printf %s "\$([A-Za-z_][A-Za-z0-9_]*)"')


def static_key(command: str) -> str | None:
    """The key in a command of exactly the form Omnigent generates, else ``None``.

    Only a ``printf %s <shlex.quote(key)>`` round-trip counts, so a user command that
    merely looks similar (``printf %s ~/key``, a glob) is left to the shell. A stock
    Windows host has no ``printf`` to run, so the key is read from the command instead.
    """
    try:
        words = shlex.split(command)
    except ValueError:
        return None
    if len(words) != 3 or words[:2] != ["printf", "%s"] or not words[2]:
        return None
    return words[2] if command == f"printf %s {shlex.quote(words[2])}" else None


def env_var_name(command: str) -> str | None:
    """The variable in a ``printf %s "$VAR"`` command, else ``None``.

    cmd.exe does not expand ``$VAR``, and a ``printf`` found on PATH would print the
    literal text, so the variable is read from the environment instead.
    """
    match = _PRINTF_ENV_VAR.fullmatch(command)
    return match.group(1) if match else None
