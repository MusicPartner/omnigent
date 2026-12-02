"""Windows probe transport and absolute-path rule for the environment filesystem."""

from __future__ import annotations

import functools
import os
import sys
from typing import Any

from omnigent.runner.python_probe import ScriptCommand, windows_python_argv


def _probe_argv(script: str) -> list[str]:
    argv = windows_python_argv(sys.executable, script)
    # Isolated mode keeps workspace files from shadowing stdlib modules.
    argv[1:1] = ["-I", "-X", "utf8"]
    return argv


def run_python_probe(module: Any) -> Any:
    """Build ``CallerProcessFilesystem._run_python_probe`` bound to *module*.

    Windows runs the interpreter by argv; other platforms keep the shell command.
    """

    async def _run_python_probe(self: Any, script: str) -> Any:
        """Run Python inside the environment, avoiding Windows shell quoting.

        :param script: Python source for the filesystem operation.
        :returns: The helper's command result.
        """
        if module.IS_WINDOWS:
            return await module._run_os_env_async(self._os_env.launch_command, _probe_argv(script))
        return await module._run_os_env_async(
            self._os_env.shell, module._python_script_command(script)
        )

    return _run_python_probe


def wrap_run_os_env_async(original: Any, module: Any) -> Any:
    """Run a marked filesystem probe by argv on Windows instead of through the shell."""

    @functools.wraps(original)
    async def _run_os_env_async(method: Any, *args: Any, **kwargs: Any) -> Any:
        if module.IS_WINDOWS and args and isinstance(args[0], ScriptCommand):
            launch = getattr(getattr(method, "__self__", None), "launch_command", None)
            if launch is not None:
                return await original(launch, _probe_argv(args[0].script))
        return await original(method, *args, **kwargs)

    return _run_os_env_async


def wrap_is_absolute_request(original: Any, module: Any) -> Any:
    """Treat Windows drive-letter and UNC paths as absolute."""

    @functools.wraps(original)
    def is_absolute_request(path: str) -> bool:
        if module.IS_WINDOWS:
            return os.path.isabs(path)
        result: bool = original(path)
        return result

    return is_absolute_request
