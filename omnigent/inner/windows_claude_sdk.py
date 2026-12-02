"""Windows adjustments for the Claude SDK executor's CLI and child environment."""

from __future__ import annotations

import functools
import os
import sys
from collections.abc import Callable, Mapping
from typing import Any

from omnigent.inner import claude_windows, windows_powershell


def prefer_native_claude(find: Callable[[], str | None]) -> Callable[[], str | None]:
    """Return ``find`` preferring a native ``claude.exe`` over npm shims on win32.

    Resolution goes through ``module`` attributes at call time so tests can patch
    ``sys`` and ``prefer_native_claude_exe`` on the executor module.
    """
    module: Any = sys.modules[find.__module__]  # type: ignore[explicit-any]  # seam rule 7
    module.prefer_native_claude_exe = claude_windows.prefer_native_claude_exe

    @functools.wraps(find)
    def wrapper() -> str | None:
        resolved = find()
        if resolved is not None and module.sys.platform == "win32":
            return module.prefer_native_claude_exe(resolved)
        return resolved

    return wrapper


def prepare_env(env: Mapping[str, str]) -> dict[str, str]:
    """Prefer a native PowerShell on PATH for the SDK child process."""
    return windows_powershell.prepare_native_powershell_env(env, installation_env=os.environ)
