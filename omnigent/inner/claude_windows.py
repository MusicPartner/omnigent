"""Windows Claude CLI resolution that avoids npm batch argument forwarding."""

from __future__ import annotations

import re
from pathlib import Path

from omnigent._platform import resolve_cli_binary


def package_of_shim(shim: Path, name: str) -> Path:
    """The folder of the npm package *name* that the batch file *shim* starts.

    npm puts it beside the shim. pnpm puts it elsewhere, and only the shim says where.
    """
    beside = shim.parent / "node_modules" / name
    try:
        text = shim.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return beside
    windows_name = re.escape(name.replace("/", "\\"))
    elsewhere = re.search(rf'"%(?:~dp0|dp0%)\\([^"%]*?\\{windows_name})\\', text)
    return shim.parent / elsewhere[1].replace("\\", "/") if elsewhere else beside


def prefer_native_claude_exe(resolved: str) -> str:
    """Prefer the native executable behind a Claude npm or pnpm shim when available.

    :param resolved: Resolved Claude executable or npm shim path.
    :returns: A native executable when found, otherwise the original path.
    """
    path = Path(resolved)
    if path.suffix.lower() not in {".cmd", ".bat"} or path.stem.lower() != "claude":
        return resolved
    package = package_of_shim(path, "@anthropic-ai/claude-code")
    # pnpm links the package to a folder that also holds the package with the native program.
    beside = package.resolve().parent.glob("claude-code-win32-*/claude.exe")
    for candidate in (package / "bin" / "claude.exe", *beside):
        try:
            # A script placeholder is at the first path when the package's own script did not run.
            with candidate.open("rb") as binary:
                if binary.read(2) == b"MZ":
                    return str(candidate)
        except OSError:
            continue
    return resolve_cli_binary("claude.exe") or resolved


def claude_terminal_program(command: str) -> str:
    """The program to start for *command*: never Claude's npm batch file or its bare name.

    Windows runs a batch file through ``cmd.exe``, which reads its arguments again: a quote
    and ``&`` in one of them would run a command. A bare name could start a program of the
    workspace, where the terminal opens.
    """
    from omnigent.errors import ErrorCode, OmnigentError

    program = prefer_native_claude_exe(resolve_cli_binary(command) or command)
    path = Path(program)
    if path.stem.lower() != "claude":
        return program
    reason = None
    if not path.is_absolute():
        reason = "No installed Claude Code was found on this computer."
    elif path.suffix.lower() in {".cmd", ".bat"}:
        reason = (
            f"{program} is only a batch file, and Windows could run parts of its arguments as "
            "commands."
        )
    if reason is not None:
        raise OmnigentError(
            # The chat keeps the first 256 characters, so the remedy comes first.
            "Claude Code was not started. Install its native program "
            f"(irm https://claude.ai/install.ps1 | iex), then start the session again. {reason}",
            code=ErrorCode.HARNESS_NOT_CONFIGURED,
        )
    return program
