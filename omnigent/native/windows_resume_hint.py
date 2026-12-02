"""Windows (PowerShell) rendering of native-wrapper resume commands."""

from __future__ import annotations

import os
import shlex
from collections.abc import Callable
from typing import Any

from omnigent.native.shell import shell_join, split_command


def wrap_format_command(
    module_globals: dict[str, Any], original: Callable[..., str]
) -> Callable[..., str]:
    """Render the resume command for PowerShell when the host is Windows."""

    def _format_native_resume_command(*args: Any, **kwargs: Any) -> str:
        if not module_globals["IS_WINDOWS"]:
            return original(*args, **kwargs)
        prefix = os.environ.get(module_globals["_RESUME_COMMAND_PREFIX_ENV_VAR"])
        if prefix:
            try:
                prefix_parts = split_command(prefix, windows=True)
            except ValueError:
                prefix_parts = []
            if prefix_parts:
                parts = [*prefix_parts, kwargs["native_command"], "--resume", kwargs["session_id"]]
                return shell_join(parts, consumer="powershell")
        # The POSIX-quoted default form round-trips exactly through shlex.
        return shell_join(shlex.split(original(*args, **kwargs)), consumer="powershell")

    return _format_native_resume_command
