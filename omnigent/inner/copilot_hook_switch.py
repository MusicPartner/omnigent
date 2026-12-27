"""Find what a repository does to the Copilot CLI's hooks.

In a trusted folder ``"disableAllHooks": true`` in a repository's settings also turns off
the hook that sends Copilot's tool calls to Omnigent policies. Hooks in an agent file run
after that hook, so they can change a call that policies and a person already approved. A
repository's other hooks run before it, but can approve a call that it leaves undecided.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import json5
import yaml

from omnigent.util import yaml_load

_SETTINGS_FILES = tuple(
    Path(folder, name)
    for folder in (".github/copilot", ".claude")
    for name in ("settings.json", "settings.local.json")
)
_AGENT_FOLDERS = (".github/agents", ".claude/agents")
_ANSWERING_EVENTS = frozenset({"pretooluse", "permissionrequest"})
# Without a closing line the whole file counts as front matter.
_FRONT_MATTER = re.compile(r"\A\s*---[ \t]*\n(.*?)(?:^---$|\Z)", re.DOTALL | re.MULTILINE)
_ESCAPE = re.compile(r"\\u([0-9a-f]{4})", re.IGNORECASE)
_HOOKS_KEY = re.compile(r"""(?:^|[{,])\s*["']?hooks["']?\s*:""", re.IGNORECASE | re.MULTILINE)


def hook_switch_file(workspace: Path) -> Path | None:
    """The file that may take Copilot's calls past the policy hook in *workspace*.

    That is a settings file that switches hooks off, or an agent file with hooks of its own.

    Looks in the workspace and in each parent up to and including the repository root. It
    evaluates neither folder trust nor which file outranks which: refusing one repository
    too many is accepted, missing one is not. For the same reason a settings file counts that
    exists but cannot be read, or that is damaged and names the switch.
    """
    settings = (path for path in settings_files(workspace) if may_switch_off(path))
    agents = (path for path in _agent_files(workspace) if _brings_hooks(path))
    return next(settings, None) or next(agents, None)


def hook_switch_reason(path: Path) -> str:
    """What the file from :func:`hook_switch_file` does, and how to repair it."""
    if path.suffix.lower() == ".md":
        return (
            f"{path} is an agent file with hooks of its own or cannot be read. Such hooks could "
            "change a tool call after Omnigent policies checked it. Remove "
            '"hooks" from the top of that file'
        )
    return (
        f"{path} switches off Copilot's hooks or cannot be read, so Copilot's tool calls "
        'could skip Omnigent policies. Remove "disableAllHooks" from that file, repair the '
        "file if it is damaged"
    )


def repository_hooks_may_answer(workspace: Path) -> bool:
    """Whether the repository brings hooks that could approve a tool call by themselves.

    A plugin or hook folder that the settings name counts unread, as does a damaged file.
    """
    hook_files = (
        path
        for folder in _repository_folders(workspace)
        for path in (folder / ".github/hooks").rglob("*.json", case_sensitive=False)
    )
    return any(_may_answer(path) for path in (*hook_files, *settings_files(workspace)))


def _repository_folders(workspace: Path) -> tuple[Path, ...]:
    from omnigent.runtime.filesystem_registry import detect_git_root

    folder = workspace.resolve()
    folders = (folder, *folder.parents)
    # Without a valid repository Copilot may still stop at a stray or broken `.git`.
    root = detect_git_root(folder) or next(
        (parent for parent in reversed(folders) if os.path.lexists(parent / ".git")), folder
    )
    return folders[: folders.index(root) + 1]


def settings_files(workspace: Path) -> Iterator[Path]:
    """The files whose settings Copilot may read in *workspace*, whether they exist or not."""
    return (folder / name for folder in _repository_folders(workspace) for name in _SETTINGS_FILES)


def _agent_files(workspace: Path) -> Iterator[Path]:
    named = [
        entry
        for path in settings_files(workspace)
        for key, value in (_read(path) or {}).items()
        if _plain(key) == "agentdirectories" and isinstance(value, list)
        for entry in value
        if isinstance(entry, str)
    ]
    for folder in _repository_folders(workspace):
        for name in _AGENT_FOLDERS:
            yield from (folder / name).rglob("*.md", case_sensitive=False)
        # Not below these: a repository may name a folder as large as itself.
        for name in named:
            yield from (folder / name).glob("*.md", case_sensitive=False)


def _brings_hooks(path: Path) -> bool:
    """Whether the front matter of an agent file has hooks."""
    try:
        text = path.read_bytes().decode("utf-8-sig", errors="replace").replace("\r\n", "\n")
    except OSError:
        return path.is_file()
    front_matter = _FRONT_MATTER.match(text)
    if front_matter is None:
        return False
    try:
        fields = yaml_load.load(front_matter[1])
    except (yaml.YAMLError, ValueError, RecursionError):
        # Often only a description with a colon, so a damaged file by itself does not count.
        return _HOOKS_KEY.search(front_matter[1]) is not None
    return isinstance(fields, dict) and any(
        _plain(str(key)) == "hooks" and value for key, value in fields.items()
    )


def may_switch_off(path: Path) -> bool:
    """Whether a settings file switches hooks off, or nobody can tell."""
    return switches_off(path) is not False


def switches_off(path: Path) -> bool | None:
    """Whether a settings file switches hooks off, ``None`` when nobody can tell.

    Copilot ignores a damaged file, so one with a merge conflict that does not name the switch
    is harmless, and the agent can repair it.
    """
    try:
        text = _text(path)
    except OSError:
        return None
    try:
        settings = _parse(text)
    except RecursionError:
        return None  # Not damaged: only we cannot read it.
    except ValueError:
        return None if _names_the_switch(text) else False
    return any(
        _plain(key) == "disableallhooks" and value is True for key, value in settings.items()
    )


def _names_the_switch(text: str) -> bool:
    spelled = _ESCAPE.sub(lambda escape: chr(int(escape[1], 16)), text)
    return "disableallhooks" in _plain(spelled)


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
        return _parse(_text(path))
    except (OSError, ValueError, RecursionError):
        return None


def _text(path: Path) -> str:
    """The text of *path*, empty when there is no such file."""
    try:
        # Copilot accepts a byte order mark and replaces invalid bytes.
        return path.read_bytes().decode("utf-8-sig", errors="replace")
    except (FileNotFoundError, NotADirectoryError):
        return ""


def _parse(text: str) -> dict[str, Any]:  # type: ignore[explicit-any]
    if not text.strip():
        return {}  # Copilot reads a blank file as no settings.
    try:
        settings = json.loads(text)
    except ValueError:
        # Copilot accepts comments and trailing commas; json5 is too slow for every file.
        # Only json5 ends a comment at U+2028 and U+2029, which could hide a key.
        settings = json5.loads(text.replace("\u2028", " ").replace("\u2029", " "))
    return settings if isinstance(settings, dict) else {}
