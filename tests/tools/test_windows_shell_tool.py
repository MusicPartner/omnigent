"""Fork tests: the built-in shell tool names cmd.exe on Windows."""

from __future__ import annotations

import pytest

from omnigent import _platform
from omnigent.tools.builtins.os_env import SysOsShellTool
from omnigent.tools.builtins.windows_shell_tool import WINDOWS_SHELL_NOTE


@pytest.mark.parametrize("is_windows", [True, False])
def test_shell_tool_description_names_cmd_on_windows(
    monkeypatch: pytest.MonkeyPatch, is_windows: bool
) -> None:
    monkeypatch.setattr(_platform, "IS_WINDOWS", is_windows)

    description = SysOsShellTool.get_schema()["function"]["description"]

    assert description.endswith(WINDOWS_SHELL_NOTE) is is_windows
    assert description.startswith("Run a shell command in the OS environment")
