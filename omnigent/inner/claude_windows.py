"""Windows Claude CLI resolution that avoids npm batch argument forwarding."""

from __future__ import annotations

import shutil
from pathlib import Path

from omnigent._platform import resolve_cli_binary


def prefer_native_claude_exe(resolved: str) -> str:
    """Prefer the native executable behind a Claude npm shim when available.

    :param resolved: Resolved Claude executable or npm shim path.
    :returns: A native executable when found, otherwise the original path.
    """
    path = Path(resolved)
    if path.suffix.lower() not in {".cmd", ".bat"} or path.stem.lower() != "claude":
        return resolved
    candidate = (
        path.parent / "node_modules" / "@anthropic-ai" / "claude-code" / "bin" / "claude.exe"
    )
    try:
        # npm can leave a script placeholder at this path when installation fails.
        with candidate.open("rb") as binary:
            if binary.read(2) == b"MZ":
                return str(candidate)
    except OSError:
        pass
    return resolve_cli_binary("claude.exe") or resolved


def claude_terminal_program(command: str) -> str:
    """The program to start for *command*, never Claude's npm batch file.

    Windows runs a batch file through ``cmd.exe``, which reads its arguments again: a quote
    and ``&`` in one of them would run a command.
    """
    program = prefer_native_claude_exe(shutil.which(command) or command)
    path = Path(program)
    if path.stem.lower() == "claude" and path.suffix.lower() in {".cmd", ".bat"}:
        raise RuntimeError(
            f"Claude Code was not started: {program} is a batch file without its native "
            "program, and Windows could run parts of its arguments as commands. Install the "
            "native program (irm https://claude.ai/install.ps1 | iex) and start the session again."
        )
    return program
