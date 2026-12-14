"""Windows command handling for the self-upgrade runner."""

from __future__ import annotations

import shlex
import sys
from collections.abc import Callable
from typing import Any

from omnigent.native.shell import shell_join, split_command


def wrap_pip_invocation(
    module_globals: dict[str, Any], original: Callable[..., str]
) -> Callable[..., str]:
    """Re-quote upstream's POSIX-quoted pip prefix for the Windows command splitter."""

    def _pip_invocation(*args: Any, **kwargs: Any) -> str:
        prefix = original(*args, **kwargs)
        if not module_globals["IS_WINDOWS"] or not sys.executable:
            return prefix
        return shell_join(shlex.split(prefix))

    return _pip_invocation


def wrap_run_upgrade(
    module_globals: dict[str, Any], original: Callable[..., int]
) -> Callable[..., int]:
    """Split upgrade commands without POSIX backslash escapes on Windows."""

    def _run_upgrade_command(command: str, *args: Any, **kwargs: Any) -> int:
        if module_globals["IS_WINDOWS"]:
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
