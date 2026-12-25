"""Find what a repository does to the Copilot CLI's hooks.

In a trusted folder ``"disableAllHooks": true`` in a repository's settings also turns off
the hook that sends Copilot's tool calls to Omnigent policies. A repository's own hooks can
approve a call that this hook leaves undecided.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import json5

_SETTINGS_FILES = tuple(
    Path(folder, name)
    for folder in (".github/copilot", ".claude")
    for name in ("settings.json", "settings.local.json")
)
_ANSWERING_EVENTS = frozenset({"pretooluse", "permissionrequest"})


def hook_switch_file(workspace: Path) -> Path | None:
    """The settings file that may switch off Copilot's hooks for a session in *workspace*.

    Looks in the workspace and in each parent up to and including the repository root. It
    evaluates neither folder trust nor which file outranks which: refusing one repository
    too many is accepted, missing one is not. For the same reason a file that exists but
    cannot be read or parsed counts.
    """
    return next((path for path in _settings_files(workspace) if _may_switch_off(path)), None)


def repository_hooks_may_answer(workspace: Path) -> bool:
    """Whether the repository brings hooks that could approve a tool call by themselves.

    A plugin or hook folder that the settings name counts unread, as does a damaged file.
    """
    hook_files = (
        path
        for folder in _repository_folders(workspace)
        for path in (folder / ".github" / "hooks").glob("*.json")
    )
    return any(_may_answer(path) for path in (*hook_files, *_settings_files(workspace)))


def _repository_folders(workspace: Path) -> tuple[Path, ...]:
    from omnigent.runtime.filesystem_registry import detect_git_root

    folder = workspace.resolve()
    folders = (folder, *folder.parents)
    # Without a valid repository Copilot may still stop at a stray or broken `.git`.
    root = detect_git_root(folder) or next(
        (parent for parent in reversed(folders) if os.path.lexists(parent / ".git")), folder
    )
    return folders[: folders.index(root) + 1]


def _settings_files(workspace: Path) -> Iterator[Path]:
    return (folder / name for folder in _repository_folders(workspace) for name in _SETTINGS_FILES)


def _may_switch_off(path: Path) -> bool:
    settings = _read(path)
    return settings is None or any(
        _plain(key) == "disableallhooks" and value is True for key, value in settings.items()
    )


def _may_answer(path: Path) -> bool:
    settings = _read(path)
    if settings is None:
        return True
    for key, value in settings.items():
        if _plain(key) in ("hookdirectories", "enabledplugins") and value:
            return True
        if _plain(key) == "hooks" and isinstance(value, dict):
            if any(_plain(event) in _ANSWERING_EVENTS for event in value):
                return True
    return False


def _plain(key: str) -> str:
    """Copilot accepts ``disable_all_hooks`` and ``DisableAllHooks`` for ``disableAllHooks``."""
    return key.replace("_", "").lower()


def _read(path: Path) -> dict[str, Any] | None:  # type: ignore[explicit-any]
    """The JSON object in *path*, empty when there is none; ``None`` when it is unreadable."""
    try:
        # Copilot accepts a byte order mark and replaces invalid bytes.
        text = path.read_bytes().decode("utf-8-sig", errors="replace")
    except (FileNotFoundError, NotADirectoryError):
        return {}
    except OSError:
        return None
    if not text.strip():
        return {}  # Copilot reads a blank file as no settings.
    try:
        try:
            settings = json.loads(text)
        except ValueError:
            # Copilot accepts comments and trailing commas; json5 is too slow for every file.
            # Only json5 ends a comment at U+2028 and U+2029, which could hide a key.
            settings = json5.loads(text.replace("\u2028", " ").replace("\u2029", " "))
    except (ValueError, RecursionError):
        return None
    return settings if isinstance(settings, dict) else {}
