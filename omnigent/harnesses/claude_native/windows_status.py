"""Windows chaining support for the Claude native statusLine wrapper."""

from __future__ import annotations

import argparse
import base64
import os
import subprocess
import sys


def parse_args(parser: argparse.ArgumentParser, argv: list[str]) -> argparse.Namespace:
    """Parse ``argv`` accepting an encoded chain command alongside ``--chain``.

    Windows settings pass the chain base64-encoded so no shell quoting applies.
    """
    parser.add_argument("--chain-b64", default=None)
    args = parser.parse_args(argv)
    if args.chain_b64:
        try:
            args.chain = base64.b64decode(args.chain_b64, validate=True).decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            print("omnigent claude status: invalid encoded chain", file=sys.stderr)
            args.chain = None
    return args


def run_chain(command: str, **kwargs: object) -> subprocess.CompletedProcess[str]:
    """Run the chained statusLine command, through Git Bash on Windows.

    :param command: Shell command string from the user's statusLine setting.
    :param kwargs: Keyword arguments for :func:`subprocess.run`.
    """
    if os.name != "nt":
        return subprocess.run(command, **kwargs)  # type: ignore[call-overload]
    from omnigent.harnesses.claude_native.windows_hooks import status_shell_command

    kwargs.update(shell=False, encoding="utf-8", errors="replace")
    return subprocess.run(status_shell_command(command), **kwargs)  # type: ignore[call-overload]
