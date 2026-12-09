"""Run the Windows CLI in Python's UTF-8 mode.

A console script starts in the ANSI code page (cp1252 on a Swedish install), so every
``open()`` without an encoding misreads UTF-8 files. UTF-8 mode can only be chosen at
interpreter start, so the CLI re-runs itself once with ``-X utf8`` and relays the exit
code. Set ``OMNIGENT_NO_UTF8_REEXEC=1`` to skip it.
"""

from __future__ import annotations

import ntpath
import os
import subprocess
import sys
from collections.abc import Mapping

from omnigent._platform import IS_WINDOWS

DISABLE_ENV = "OMNIGENT_NO_UTF8_REEXEC"
_REEXEC_MARKER_ENV = "OMNIGENT_UTF8_REEXEC"
_CLI_NAMES = frozenset({"omni", "omnigent"})
_CLI_MODULES = frozenset({"omnigent", "omnigent.cli", "omnigent.__main__"})
_OPTIONS_WITH_VALUE = frozenset({"-X", "-W"})


def cli_arguments(orig_argv: list[str]) -> list[str] | None:
    """The CLI arguments of an interpreter command line that runs ``omni``/``omnigent``.

    ``None`` when the interpreter runs anything else.
    """
    index = 1
    while index < len(orig_argv):
        token = orig_argv[index]
        if token == "-m":
            if index + 1 < len(orig_argv) and orig_argv[index + 1] in _CLI_MODULES:
                return orig_argv[index + 2 :]
            return None
        if token == "-c":
            return None
        if token in _OPTIONS_WITH_VALUE:
            index += 2
            continue
        if token.startswith("-"):
            index += 1
            continue
        stem = os.path.splitext(ntpath.basename(token))[0].lower()
        if stem.removesuffix("-script") in _CLI_NAMES:
            return orig_argv[index + 1 :]
        return None
    return None


def is_cli_invocation(orig_argv: list[str]) -> bool:
    """Whether the interpreter was started for the ``omni``/``omnigent`` command line."""
    return cli_arguments(orig_argv) is not None


def utf8_command(orig_argv: list[str], executable: str) -> list[str]:
    """The interpreter command line of this process, with UTF-8 mode switched on."""
    return [executable, "-X", "utf8", *orig_argv[1:]]


def child_environment(environ: Mapping[str, str]) -> dict[str, str]:
    """The re-exec child's environment.

    The marker stops a second re-exec. ``PYTHONUTF8=1`` carries UTF-8 mode to the
    Python processes the child starts, such as a background server, which inherit the
    marker and so never re-exec themselves. A user's own ``PYTHONUTF8`` is kept.
    """
    return {"PYTHONUTF8": "1", **environ, _REEXEC_MARKER_ENV: "1"}


def reexec_if_needed() -> None:
    """Re-run this CLI process in UTF-8 mode and exit with the child's status."""
    if (
        not IS_WINDOWS
        or sys.flags.utf8_mode
        or os.environ.get(DISABLE_ENV)
        or os.environ.get(_REEXEC_MARKER_ENV)
    ):
        return
    orig_argv = getattr(sys, "orig_argv", None)
    if not orig_argv or not is_cli_invocation(orig_argv):
        return
    try:
        child = subprocess.Popen(
            utf8_command(orig_argv, sys.executable), env=child_environment(os.environ)
        )
    except OSError:
        return
    # Ctrl+C reaches both processes; the child handles it, this one keeps waiting.
    while True:
        try:
            status = child.wait()
            break
        except KeyboardInterrupt:
            continue
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(status)
