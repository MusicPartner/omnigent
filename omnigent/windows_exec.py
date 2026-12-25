"""Windows fork helper: resolve executables from PATH only, never the current directory."""

from __future__ import annotations

import functools
import os
import shutil
from collections.abc import Callable
from typing import Any

from omnigent._platform import IS_WINDOWS

NO_CWD_SEARCH = "NoDefaultCurrentDirectoryInExePath"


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


def ignore_current_directory() -> None:
    """Make this process find bare program names on PATH only.

    A runner starts in the workspace, where a cloned ``git.exe`` would otherwise run in place
    of the installed one. The variable is set below ``os.environ``, so an agent's shell, which
    gets a copy of that, still finds a build script in its own folder.
    """
    if not IS_WINDOWS:
        return
    import ctypes

    # Windows-only in ctypes, so not in the type stubs other platforms use.
    kernel32: Any = vars(ctypes)["WinDLL"]("kernel32", use_last_error=True)
    kernel32.SetEnvironmentVariableW(NO_CWD_SEARCH, "1")


def is_batch_file(program: str) -> bool:
    """Whether Windows runs *program* through cmd.exe."""
    return IS_WINDOWS and program.lower().endswith((".cmd", ".bat"))


def resolve_on_path(name: str) -> str | None:
    """Resolve *name* on PATH only; Windows otherwise searches the current directory first."""
    ignore_current_directory()
    found = shutil.which(name)
    # A relative PATH entry such as ``.`` is the current directory again.
    return None if found and IS_WINDOWS and not os.path.isabs(found) else found
