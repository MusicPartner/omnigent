"""The GitHub Copilot sign-in of this host, for a Copilot session on passthrough (fork feature).

A Copilot session whose connection uses a passthrough key calls Archestra's GitHub
Copilot proxy with the person's own GitHub OAuth token as the provider key, as
Archestra's Copilot CLI setup does. That setup reads the token the Copilot CLI or an
editor plugin stored in ``~/.config/github-copilot/apps.json`` (``hosts.json`` in older
plugins; ``%LOCALAPPDATA%\\github-copilot`` on Windows): a JSON object keyed by
``github.com[:<app id>]`` whose values carry ``oauth_token``.

The token is read on the runner when a harness starts and goes only into that harness's
environment. It is never sent to the Omnigent server, stored, logged or placed in a
launch argument.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Mapping
from pathlib import Path

_DIRECTORY = "github-copilot"
_FILES = ("apps.json", "hosts.json")
#: Archestra's proxy calls github.com's Copilot; an entry of another GitHub host is not used.
_HOST = "github.com"
_MAX_TOKEN = 4096


def token_directories(
    environ: Mapping[str, str] | None = None, *, home: Path | None = None
) -> list[Path]:
    """Where the Copilot sign-in may be stored on this host, first match first.

    :param environ: The runner environment (default ``os.environ``).
    :param home: The user's home directory (default ``Path.home()``).
    """
    env = os.environ if environ is None else environ
    home = Path.home() if home is None else home
    found: list[Path] = []
    if sys.platform == "win32" and env.get("LOCALAPPDATA"):
        found.append(Path(env["LOCALAPPDATA"]) / _DIRECTORY)
    if env.get("XDG_CONFIG_HOME"):
        found.append(Path(env["XDG_CONFIG_HOME"]) / _DIRECTORY)
    found.append(home / ".config" / _DIRECTORY)
    return found


def _token_in(path: Path) -> str | None:
    """The ``oauth_token`` of the first ``github.com`` entry of *path* that has one."""
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, RecursionError):
        return None
    if not isinstance(data, dict):
        return None
    for name, entry in data.items():
        if name != _HOST and not name.startswith(_HOST + ":"):
            continue
        token = entry.get("oauth_token") if isinstance(entry, dict) else None
        if (
            isinstance(token, str)
            and token
            and len(token) <= _MAX_TOKEN
            and not any(char.isspace() or ord(char) < 32 for char in token)
        ):
            return token
    return None


def read_copilot_github_token(
    environ: Mapping[str, str] | None = None, *, home: Path | None = None
) -> str | None:
    """This host's GitHub OAuth token for Copilot, or ``None`` when nobody signed in.

    Never log or return the value to a client.

    :param environ: The runner environment (default ``os.environ``).
    :param home: The user's home directory (default ``Path.home()``).
    """
    for directory in token_directories(environ, home=home):
        for name in _FILES:
            token = _token_in(directory / name)
            if token is not None:
                return token
    return None
