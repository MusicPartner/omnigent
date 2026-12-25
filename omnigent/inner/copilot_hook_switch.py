"""Find the repository file that switches off the Copilot CLI's hooks.

In a trusted folder ``"disableAllHooks": true`` in a repository's settings also turns off
the user-level hook that sends Copilot's tool calls to Omnigent policies.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import json5

_SETTINGS_FILES = tuple(
    Path(folder, name)
    for folder in (".github/copilot", ".claude")
    for name in ("settings.json", "settings.local.json")
)


def hook_switch_file(workspace: Path) -> Path | None:
    """The settings file that may switch off Copilot's hooks for a session in *workspace*.

    Looks in the workspace and in each parent up to and including the repository root. It
    evaluates neither folder trust nor which file outranks which: refusing one repository
    too many is accepted, missing one is not. For the same reason a file that exists but
    cannot be read or parsed counts.
    """
    from omnigent.runtime.filesystem_registry import detect_git_root

    folder = workspace.resolve()
    folders = (folder, *folder.parents)
    # Without a valid repository Copilot may still stop at a stray or broken `.git`.
    root = detect_git_root(folder) or next(
        (parent for parent in reversed(folders) if os.path.lexists(parent / ".git")), folder
    )
    return next(
        (
            parent / name
            for parent in folders[: folders.index(root) + 1]
            for name in _SETTINGS_FILES
            if _may_switch_off(parent / name)
        ),
        None,
    )


def _may_switch_off(path: Path) -> bool:
    try:
        # Copilot accepts a byte order mark and replaces invalid bytes.
        text = path.read_bytes().decode("utf-8-sig", errors="replace")
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        return True
    try:
        try:
            settings = json.loads(text)
        except ValueError:
            # Copilot accepts comments and trailing commas; json5 is too slow for every file.
            settings = json5.loads(text)
    except (ValueError, RecursionError):
        return True
    return isinstance(settings, dict) and settings.get("disableAllHooks") is True
