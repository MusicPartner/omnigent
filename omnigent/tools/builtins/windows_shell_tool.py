"""Tell the model which shell ``sys_os_shell`` runs on a Windows host."""

from __future__ import annotations

import functools
from collections.abc import Callable
from typing import Any

from omnigent import _platform

WINDOWS_SHELL_NOTE = (
    " On this Windows host the command runs in cmd.exe; for PowerShell, run "
    '`powershell -NoProfile -Command "..."`.'
)


def wrap_description(original: Callable[[Any], str]) -> Callable[[Any], str]:  # type: ignore[explicit-any]
    """Append :data:`WINDOWS_SHELL_NOTE` to ``SysOsShellTool.description`` on Windows.

    Models write PowerShell on Windows by default, which fails in cmd.exe and costs
    a turn (and an approval when a policy cannot read it as cmd).
    """

    @functools.wraps(original)
    def description(cls: Any) -> str:  # type: ignore[explicit-any]
        text = original(cls)
        return text + WINDOWS_SHELL_NOTE if _platform.IS_WINDOWS else text

    return description
