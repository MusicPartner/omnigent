"""Windows shell/env helpers for the native Codex app-server, kept out of ``app_server``."""

from __future__ import annotations

import re
from pathlib import Path

from omnigent.inner.windows_powershell import prepare_native_powershell_env
from omnigent.native import shell as native_shell
from omnigent.native.shell import shell_join
from omnigent.native.windows_python import windowless_python

__all__ = [
    "codex_hook_command_line",
    "prepare_native_powershell_env",
    "shell_join",
    "windows_hook_command",
]

# Characters PowerShell and cmd.exe both take literally in an unquoted argument.
_PLAIN_ARGUMENT = re.compile(r"^[A-Za-z0-9_\-./:~=]+$")


def _short_path(path: str) -> str | None:
    """Return the 8.3 short form of an existing *path*, or ``None`` when unavailable."""
    import ctypes

    buffer = ctypes.create_unicode_buffer(32768)
    # vars(): ctypes.windll exists only on Windows, and the type checker runs on Linux.
    kernel32 = vars(ctypes)["windll"].kernel32
    length = kernel32.GetShortPathNameW(path, buffer, len(buffer))
    return buffer.value if 0 < length < len(buffer) else None


def _plain_argument(argument: str) -> str:
    """Return *argument* with forward slashes, shortened to 8.3 form when it needs quoting."""
    if not _PLAIN_ARGUMENT.match(argument.replace("\\", "/")):
        short = _short_path(argument)
        if short is not None:
            argument = short
    return argument.replace("\\", "/")


def codex_hook_command_line(parts: list[str]) -> str:
    """
    Format a hook argv as one command line that runs under PowerShell and cmd.exe alike.

    Codex runs hook commands through the session's PowerShell, which rejects a quoted
    program path followed by arguments (``"C:/a b/python.exe" -I``): the hook never
    starts and Codex lets the tool run. Paths needing quotes use their 8.3 short form;
    when that is unavailable the PowerShell call operator is used instead. The
    interpreter is the windowless ``pythonw.exe`` beside it, when present.

    :param parts: Hook argv, e.g. ``["C:/Py 3/python.exe", "-I", "-m", "pkg.hook"]``.
    :returns: e.g. ``"C:/PY3~1/pythonw.exe -I -m pkg.hook"``.
    """
    plain = [_plain_argument(part) for part in [windowless_python(parts[0]), *parts[1:]]]
    if all(_PLAIN_ARGUMENT.match(part) for part in plain):
        return " ".join(plain)
    return shell_join(plain, consumer="powershell")


def windows_hook_command(
    python: str, module: str, subcommand: str, bridge_dir: Path
) -> str | None:
    """
    Format a Codex hook command for the Windows shell.

    :param python: Python executable the hook runs under.
    :param module: Hook module passed to ``-m``.
    :param subcommand: Hook subcommand, e.g. ``"evaluate-policy"``.
    :param bridge_dir: Native Codex bridge directory passed as ``--bridge-dir``.
    :returns: The Windows command line, or ``None`` off Windows so the caller
        keeps its POSIX ``shlex`` formatting. ``-X utf8`` keeps non-ASCII tool
        input intact (``-I`` ignores ``PYTHONUTF8``).
    """
    if not native_shell.IS_WINDOWS:
        return None
    return codex_hook_command_line(
        [python, "-X", "utf8", "-I", "-m", module, subcommand, "--bridge-dir", str(bridge_dir)]
    )
