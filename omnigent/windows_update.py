"""Windows command handling for the self-upgrade runner."""

from __future__ import annotations

import shlex
import sys
from collections.abc import Callable
from typing import Any

from omnigent import _platform
from omnigent.native.shell import shell_join, split_command


def wrap_pip_invocation(original: Callable[..., str]) -> Callable[..., str]:
    """Re-quote upstream's POSIX-quoted pip prefix for the Windows command splitter."""

    def _pip_invocation(*args: Any, **kwargs: Any) -> str:
        prefix = original(*args, **kwargs)
        if not _platform.IS_WINDOWS or not sys.executable:
            return prefix
        return shell_join(shlex.split(prefix))

    return _pip_invocation


def wrap_run_upgrade(original: Callable[..., int]) -> Callable[..., int]:
    """Split upgrade commands without POSIX backslash escapes on Windows."""

    def _run_upgrade_command(command: str, *args: Any, **kwargs: Any) -> int:
        if _platform.IS_WINDOWS:
            try:
                argv = split_command(command, windows=True)
            except ValueError:
                return original(command, *args, **kwargs)
            # Re-quoting makes the upstream POSIX split yield the same argv.
            try:
                posix_argv: list[str] | None = shlex.split(command)
            except ValueError:
                posix_argv = None
            if posix_argv != argv:
                command = shlex.join(argv)
        return original(command, *args, **kwargs)

    return _run_upgrade_command
