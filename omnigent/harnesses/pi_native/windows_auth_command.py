"""Windows quoting for the Pi ``!command`` auth helper line."""

from __future__ import annotations

import functools
import shlex
import subprocess
from collections.abc import Callable
from typing import Any

from omnigent import _platform


def wrap_auth_command(original: Callable[..., str]) -> Callable[..., str]:
    """Re-quote the helper argv for ``cmd``, which cannot parse POSIX single quotes."""

    @functools.wraps(original)
    def wrap_auth_command(*args: Any, **kwargs: Any) -> str:
        line = original(*args, **kwargs)
        if not _platform.IS_WINDOWS or not line.startswith("!"):
            return line
        return "!" + subprocess.list2cmdline(shlex.split(line[1:]))

    return wrap_auth_command
