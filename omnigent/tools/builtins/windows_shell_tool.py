"""Tell the model which shell ``sys_os_shell`` runs on a Windows host."""

from __future__ import annotations

import functools
from collections.abc import Callable
from typing import Any

from omnigent import _platform

POWERSHELL_NOTE = " On this Windows host the command runs in PowerShell."
CMD_NOTE = (
    " On this Windows host the command runs in cmd.exe; for PowerShell, run "
    '`powershell -NoProfile -Command "..."`.'
)


def windows_shell_note() -> str:
    """The note for this host's built-in shell, empty off Windows."""
    if not _platform.IS_WINDOWS:
        return ""
    from omnigent.inner.windows_os_shell import runs_powershell

    return POWERSHELL_NOTE if runs_powershell() else CMD_NOTE


def wrap_watch_description(original: Callable[[Any], str]) -> Callable[[Any], str]:  # type: ignore[explicit-any]
    """Name cmd.exe in ``SysWatchSetTool.description``: a check runs there, never in PowerShell."""

    @functools.wraps(original)
    def description(cls: Any) -> str:  # type: ignore[explicit-any]
        return original(cls) + (CMD_NOTE if _platform.IS_WINDOWS else "")

    return description


def wrap_description(original: Callable[[Any], str]) -> Callable[[Any], str]:  # type: ignore[explicit-any]
    """Append :func:`windows_shell_note` to ``SysOsShellTool.description``.

    Without it models guess the shell, and a command in the wrong dialect fails and
    costs a turn.
    """

    @functools.wraps(original)
    def description(cls: Any) -> str:  # type: ignore[explicit-any]
        return original(cls) + windows_shell_note()

    return description
