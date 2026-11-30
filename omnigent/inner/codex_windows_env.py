"""Windows shell/env helpers for the native Codex app-server, kept out of ``app_server``."""

from __future__ import annotations

from pathlib import Path

from omnigent.inner.windows_powershell import prepare_native_powershell_env
from omnigent.native import shell as native_shell
from omnigent.native.shell import shell_join

__all__ = ["prepare_native_powershell_env", "shell_join", "windows_hook_command"]


def windows_hook_command(
    python: str, module: str, subcommand: str, bridge_dir: Path
) -> str | None:
    """
    Format a Codex hook command for the Windows shell.

    :param python: Python executable the hook runs under.
    :param module: Hook module passed to ``-m``.
    :param subcommand: Hook subcommand, e.g. ``"evaluate-policy"``.
    :param bridge_dir: Native Codex bridge directory passed as ``--bridge-dir``.
    :returns: The Windows-quoted command, or ``None`` off Windows so the caller
        keeps its POSIX ``shlex`` formatting.
    """
    if not native_shell.IS_WINDOWS:
        return None
    return shell_join([python, "-I", "-m", module, subcommand, "--bridge-dir", str(bridge_dir)])
