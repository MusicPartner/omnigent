"""Fork tests: the built-in shell tool names the shell it runs on Windows."""

from __future__ import annotations

import pytest

from omnigent import _platform
from omnigent.inner import windows_os_shell
from omnigent.tools.builtins import windows_shell_tool
from omnigent.tools.builtins.os_env import SysOsShellTool


@pytest.mark.parametrize(
    ("is_windows", "powershell", "note"),
    [
        (True, "C:/ps/pwsh.exe", windows_shell_tool.POWERSHELL_NOTE),
        (True, None, windows_shell_tool.CMD_NOTE),
        (False, "C:/ps/pwsh.exe", ""),
    ],
)
def test_shell_tool_description_names_the_windows_shell(
    monkeypatch: pytest.MonkeyPatch, is_windows: bool, powershell: str | None, note: str
) -> None:
    monkeypatch.setattr(_platform, "IS_WINDOWS", is_windows)
    monkeypatch.setattr(windows_os_shell, "native_powershell", lambda: powershell)

    description = SysOsShellTool.get_schema()["function"]["description"]

    assert description == (
        "Run a shell command in the OS environment and return stdout, stderr, and exit_code."
        + note
    )
