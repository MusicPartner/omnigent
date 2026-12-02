"""Native Windows launch helpers for the Claude native wrapper."""

from __future__ import annotations

import os
import shutil

import click

from omnigent._platform import IS_WINDOWS
from omnigent.inner.windows_powershell import prepare_native_powershell_env
from omnigent.native.mux import terminal_mux_command, terminal_mux_program


def mux_program() -> str:
    """Return the host terminal multiplexer executable name."""
    return terminal_mux_program(windows=IS_WINDOWS)


def mux_prefix(socket_path: str) -> list[str]:
    """Return the multiplexer executable and socket arguments for ``socket_path``."""
    return terminal_mux_command(socket_path, windows=IS_WINDOWS)


def preflight_mux() -> None:
    """Fail when the host multiplexer is missing from the local PATH.

    :raises click.ClickException: When the multiplexer cannot be found.
    """
    mux = mux_program()
    if shutil.which(mux) is None:
        raise click.ClickException(
            f"{mux} was not found on local PATH. The native Claude wrapper "
            f"launches Claude through the local runner's {mux} terminal."
        )


def finalize_terminal_env(terminal_env: dict[str, str]) -> dict[str, str]:
    """Add the PowerShell settings the native pane needs on Windows."""
    return prepare_native_powershell_env(terminal_env, installation_env=os.environ)


def resolve_claude_command(command: str | None, default: str) -> str:
    """Return the stripped Claude command, falling back to ``default`` when blank."""
    stripped = command.strip() if isinstance(command, str) else ""
    return stripped or default
