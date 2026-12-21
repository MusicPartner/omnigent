"""Static-key auth commands, recognised so Windows can answer them without a shell."""

from __future__ import annotations

import shlex


def static_key(command: str) -> str | None:
    """The key in a command of exactly the form Omnigent generates, else ``None``.

    Only a ``printf %s <shlex.quote(key)>`` round-trip counts, so a user command that
    merely looks similar (``printf %s "$KEY"``, ``printf %s ~/key``, a glob) is left
    to the shell. A stock Windows host has no ``printf`` to run, so the key is read
    from the command instead.
    """
    try:
        words = shlex.split(command)
    except ValueError:
        return None
    if len(words) != 3 or words[:2] != ["printf", "%s"] or not words[2]:
        return None
    return words[2] if command == f"printf %s {shlex.quote(words[2])}" else None
