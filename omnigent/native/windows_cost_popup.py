"""PowerShell command encoding for the native cost popup on Windows."""

from __future__ import annotations

import base64
import json
import shutil
from collections.abc import Callable
from typing import Any

from omnigent import _platform
from omnigent.native.mux import terminal_mux_command
from omnigent.native.shell import shell_join


def windows_popup_command(argv: list[str]) -> str:
    """Encode popup arguments for the isolated Python PowerShell consumer."""
    # Only ASCII base64 crosses PowerShell's native argument parser, including
    # older pwsh releases with legacy embedded-double-quote handling.
    payload = base64.b64encode(json.dumps(argv[4:], ensure_ascii=True).encode()).decode("ascii")
    bootstrap = (
        "import base64,json,runpy,sys;"
        "sys.argv=['omnigent.native.native_cost_popup',*json.loads(base64.b64decode(sys.argv[1]))];"
        "runpy.run_module('omnigent.native.native_cost_popup',run_name='__main__')"
    )
    return shell_join(
        [argv[0], "-I", "-X", "utf8", "-c", bootstrap, payload], consumer="powershell"
    )


def mux_command(socket_path: str) -> list[str]:
    """Return the host multiplexer prefix for the popup's socket."""
    return terminal_mux_command(socket_path, windows=_platform.IS_WINDOWS)


def build_popup_command(argv: list[str]) -> str | None:
    """Serialize for tmux sh or psmux's fixed pwsh popup consumer."""
    if not _platform.IS_WINDOWS:
        return shell_join(argv, consumer="posix")
    if shutil.which("pwsh") is None:
        return None
    return windows_popup_command(argv)


def wrap_launcher(original: Callable[..., None]) -> Callable[..., None]:
    """Skip the popup on Windows when no pwsh can consume it."""

    def launcher(*args: Any, **kwargs: Any) -> None:
        if _platform.IS_WINDOWS and shutil.which("pwsh") is None:
            return
        original(*args, **kwargs)

    return launcher


class PopupShlex:
    """Stand-in for ``shlex`` in the popup module: ``join`` serializes for the popup's shell."""

    def __init__(self, real: Any) -> None:
        self._real = real

    def join(self, argv: list[str]) -> str:
        return build_popup_command(argv) or ""

    def __getattr__(self, name: str) -> Any:
        return getattr(self._real, name)
