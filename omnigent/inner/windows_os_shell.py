"""Run the built-in OS shell (``sys_os_shell``) in PowerShell on Windows.

Upstream runs it in cmd.exe, but the models write PowerShell on Windows, like every
other Windows shell Omnigent drives (Claude's PowerShell tool, Codex, Copilot), so
the first command of a turn often failed in cmd. A native PowerShell 7 is preferred
over a Store install, then Windows PowerShell; without either, cmd.exe stays.
"""

from __future__ import annotations

import functools
import os
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

from omnigent import _platform
from omnigent.inner.windows_os_launch import LaunchCommand

_CMD_NAMES = frozenset({"cmd.exe", "cmd"})
_PWSH_NAMES = frozenset({"pwsh.exe", "pwsh"})
_WINDOWS_POWERSHELL_NAMES = frozenset({"powershell.exe", "powershell"})
POWERSHELL_NAMES = _PWSH_NAMES | _WINDOWS_POWERSHELL_NAMES
_PWSH_FLAGS = ("-NoLogo", "-NoProfile", "-NonInteractive", "-Command")
# PowerShell 7 colours its error records even when its output is redirected.
_PLAIN_ERRORS = "$PSStyle.OutputRendering = 'PlainText'; "
# -Command exits 1 when its last statement failed; report a failed native command's own
# exit code instead, as a POSIX shell does.
_EXIT_CODE = "\nif (-not $?) { if ($LASTEXITCODE) { exit $LASTEXITCODE }; exit 1 }"


def native_powershell() -> str | None:
    """
    Return the PowerShell the built-in shell runs, or ``None`` when none is installed.

    :returns: ``pwsh.exe`` from Program Files or a non-Store ``PATH`` entry, else
        ``powershell.exe``, e.g. ``"C:/Program Files/PowerShell/7/pwsh.exe"``.
    """
    for key in ("ProgramW6432", "ProgramFiles"):
        root = os.environ.get(key)
        if root and (candidate := Path(root) / "PowerShell" / "7" / "pwsh.exe").is_file():
            return str(candidate)
    found = shutil.which("pwsh")
    if found and not any(part.casefold() == "windowsapps" for part in Path(found).parts):
        return found
    return shutil.which("powershell")


def runs_powershell() -> bool:
    """Whether this machine's built-in OS shell runs PowerShell."""
    return _platform.IS_WINDOWS and native_powershell() is not None


def wrap_post_init(original: Callable[[Any], None]) -> Callable[[Any], None]:
    """Swap cmd.exe for PowerShell before ``CallerProcessOSEnvironment`` builds its helper."""

    @functools.wraps(original)
    def __post_init__(self: Any) -> None:
        if _platform.IS_WINDOWS and Path(self.shell_path).name.lower() in _CMD_NAMES:
            self.shell_path = native_powershell() or self.shell_path
        original(self)

    return __post_init__


def wrap_shell_argv(original: Callable[[str, str], list[str]]) -> Callable[[str, str], list[str]]:
    """Run PowerShell without a profile, banner or prompts; keep errors plain and exit codes.

    A launch command is an argv already and takes no shell, on any platform.
    """

    @functools.wraps(original)
    def _shell_argv(shell_path: str, command: str) -> list[str]:
        if isinstance(command, LaunchCommand):
            return command.argv
        name = Path(shell_path).name.lower()
        if name in _PWSH_NAMES:
            return [shell_path, *_PWSH_FLAGS, _PLAIN_ERRORS + command + _EXIT_CODE]
        if name in _WINDOWS_POWERSHELL_NAMES:
            return [shell_path, *_PWSH_FLAGS, command + _EXIT_CODE]
        return original(shell_path, command)

    return _shell_argv
