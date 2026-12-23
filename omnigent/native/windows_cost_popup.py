"""PowerShell command encoding for the native cost popup on Windows."""

from __future__ import annotations

import base64
import json
from collections.abc import Callable
from typing import Any

from omnigent._platform import IS_WINDOWS
from omnigent.native.mux import terminal_mux_command


def windows_popup_command(argv: list[str], *, shell_join: Callable[..., str]) -> str:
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


def mux_command(namespace: dict[str, Any], socket_path: str) -> list[str]:
    """Return the host multiplexer prefix; the popup module's own platform flag wins."""
    return terminal_mux_command(socket_path, windows=namespace.get("IS_WINDOWS", IS_WINDOWS))


def popup_command(namespace: dict[str, Any], argv: list[str]) -> str:
    """Serialize the popup argv through the module's ``_popup_command`` hook."""
    command = namespace["_popup_command"](argv)
    return command if command is not None else ""


def build_popup_command(namespace: dict[str, Any], argv: list[str]) -> str | None:
    """Serialize for tmux sh or psmux's fixed pwsh popup consumer."""
    shell_join = namespace["shell_join"]
    if not namespace["IS_WINDOWS"]:
        return shell_join(argv, consumer="posix")
    if namespace["shutil"].which("pwsh") is None:
        return None
    return windows_popup_command(argv, shell_join=shell_join)


def wrap_launcher(namespace: dict[str, Any], original: Callable[..., None]) -> Callable[..., None]:
    """Skip the popup on Windows when no pwsh can consume it."""

    def launcher(*args: Any, **kwargs: Any) -> None:
        if namespace["IS_WINDOWS"] and namespace["shutil"].which("pwsh") is None:
            return
        original(*args, **kwargs)

    return launcher


class PopupShlex:
    """Stand-in for ``shlex`` in the popup module: ``join`` serializes via the popup hook."""

    def __init__(self, namespace: dict[str, Any], real: Any) -> None:
        self._namespace = namespace
        self._real = real

    def join(self, argv: list[str]) -> str:
        return popup_command(self._namespace, argv)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._real, name)
