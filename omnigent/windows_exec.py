"""Windows fork helper: resolve executables from PATH only, never the current directory."""

from __future__ import annotations

import functools
import os
import shutil
import threading
from collections.abc import Callable
from typing import Any

NO_CWD_SEARCH = "NoDefaultCurrentDirectoryInExePath"
_ENV_LOCK = threading.Lock()


def path_only_cmd_argv(command: str) -> list[str]:
    """Return the argv that runs *command* under cmd, finding bare program names on PATH only.

    For a command started in the workspace: cmd would otherwise run a file of that name there.
    """
    return [os.environ.get("COMSPEC") or "cmd.exe", "/c", f"set {NO_CWD_SEARCH}=1&&{command}"]


def wrap_default_shell_argv(
    original: Callable[[str], list[str]], module: Any
) -> Callable[[str], list[str]]:
    """Use :func:`path_only_cmd_argv` on Windows; every caller runs an auth command."""

    @functools.wraps(original)
    def default_shell_argv(command: str) -> list[str]:
        return path_only_cmd_argv(command) if module.IS_WINDOWS else original(command)

    return default_shell_argv


def resolve_on_path(name: str) -> str | None:
    """Resolve *name* on PATH only; Windows otherwise searches the current directory first."""
    found = shutil.which(name)
    if found is None:
        return None
    cwd = os.path.normcase(os.path.realpath(os.getcwd()))
    if os.path.normcase(os.path.realpath(os.path.dirname(found) or ".")) != cwd:
        return found
    on_path = any(
        entry and os.path.normcase(os.path.realpath(entry)) == cwd
        for entry in os.environ.get("PATH", "").split(os.pathsep)
    )
    if on_path:
        return found
    # Search PATH again without the current directory, so a real install is still found.
    with _ENV_LOCK:
        previous = os.environ.get(NO_CWD_SEARCH)
        os.environ[NO_CWD_SEARCH] = "1"
        try:
            found = shutil.which(name)
        finally:
            if previous is None:
                os.environ.pop(NO_CWD_SEARCH, None)
            else:
                os.environ[NO_CWD_SEARCH] = previous
    if found and os.path.normcase(os.path.realpath(os.path.dirname(found))) == cwd:
        return None
    return found
