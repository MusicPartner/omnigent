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
from dataclasses import dataclass, field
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


@dataclass(frozen=True)
class CopilotSignIn:
    """The ``github.com`` entry passthrough uses: its file name, token and GitHub login."""

    file_name: str
    token: str = field(repr=False)
    login: str | None


def _entry_in(path: Path) -> tuple[str, str | None] | None:
    """The ``oauth_token`` and ``user`` of the first ``github.com`` entry with a token."""
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, RecursionError):
        return None
    if not isinstance(data, dict):
        return None
    for name, entry in data.items():
        if name != _HOST and not name.startswith(_HOST + ":"):
            continue
        if not isinstance(entry, dict):
            continue
        token = entry.get("oauth_token")
        if (
            isinstance(token, str)
            and token
            and len(token) <= _MAX_TOKEN
            and not any(char.isspace() or ord(char) < 32 for char in token)
        ):
            user = entry.get("user")
            return token, user if isinstance(user, str) and user else None
    return None


def find_copilot_sign_in(
    environ: Mapping[str, str] | None = None, *, home: Path | None = None
) -> CopilotSignIn | None:
    """This host's Copilot sign-in, or ``None`` when nobody signed in.

    :param environ: The runner environment (default ``os.environ``).
    :param home: The user's home directory (default ``Path.home()``).
    """
    for directory in token_directories(environ, home=home):
        for name in _FILES:
            found = _entry_in(directory / name)
            if found is not None:
                return CopilotSignIn(name, *found)
    return None


def read_copilot_github_token(
    environ: Mapping[str, str] | None = None, *, home: Path | None = None
) -> str | None:
    """This host's GitHub OAuth token for Copilot, or ``None`` when nobody signed in.

    Never log or return the value to a client.

    :param environ: The runner environment (default ``os.environ``).
    :param home: The user's home directory (default ``Path.home()``).
    """
    sign_in = find_copilot_sign_in(environ, home=home)
    return sign_in.token if sign_in is not None else None
