"""Direct Windows Python argv for filesystem probes.

Windows has no reliable ``python3`` command; App alias stubs can be non-runnable.
"""

from __future__ import annotations

import functools
from typing import Any

from omnigent import _platform


def windows_python_argv(python: str, script: str) -> list[str]:
    """Build interpreter argv without sending the path or script through a shell.

    :param python: Interpreter path, normally the runner's ``sys.executable``.
    :param script: Python source to run.
    :returns: Interpreter, ``-c``, and the original script.
    """
    return [python, "-c", script]


class ScriptCommand(str):
    """A ``python3 -c`` shell command that remembers the script it runs."""

    script: str

    def __new__(cls, command: str, script: str) -> ScriptCommand:
        instance = super().__new__(cls, command)
        instance.script = script
        return instance

    def __getnewargs__(self) -> tuple[str, str]:  # type: ignore[override]
        return (str(self), self.script)


def wrap_script_command(original: Any) -> Any:
    """Mark the helper command with its script so a local Windows run can use argv."""

    @functools.wraps(original)
    def _python_script_command(script: str) -> str:
        command: str = original(script)
        return ScriptCommand(command, script) if _platform.IS_WINDOWS else command

    return _python_script_command
