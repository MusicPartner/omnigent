"""Find what a repository, or the person's Copilot folder, does to the Copilot CLI's hooks.

In a trusted folder ``"disableAllHooks": true`` in a repository's settings also turns off
the hook that sends Copilot's tool calls to Omnigent policies. Hooks in an agent file run
after that hook, so they can change a call that policies and a person already approved. A
repository's other hooks run before it, but can approve a call that it leaves undecided.
The agent's shell can write the person's own settings and hooks too, so these count as well.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import textwrap
from collections.abc import Iterable, Iterator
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
# In Copilot's order; the last one since its version 1.0.129.
_SKILL_FOLDERS = (".github/skills", ".agents/skills", ".claude/skills", ".copilot/skills")
_ANSWERING_EVENTS = frozenset({"pretooluse", "permissionrequest"})
# The texts of `omnigent-ask-all.json`, which our releases up to 0.26 left in the person's
# folder, by their SHA-256. It says nothing without a variable that only they set.
_OUR_OLD_HOOK_FILES = frozenset(
    {
        "e671e578503ea675b53d4e3ab021cdd1709898f532343493f45ee50e11e17759",
        "36e3f79fa2aa82b25497654bbcc56306de57552f95a5f8ad532954b15c5b9cd1",
        "645591ab0f4950f272ae03dc7147336c5e53854749a32c9316ae1584feadcf9e",
    }
)
#: Why a session is stopped when its policy hook never ran, with each cause and what to do. The
#: setting of an organization takes no exception: only hooks it installs itself still run.
HOOK_NOT_RUN = (
    "GitHub Copilot did not run Omnigent's policy hook, so its tool calls would skip the "
    "policies, and Omnigent stopped it. One of these causes it. An organization setting that "
    "allows only its own hooks (allowManagedHooksOnly): ask your GitHub Copilot administrator to "
    "turn it off. The agent's sandbox has no network or has egress rules: allow the network and "
    "remove the rules. GitHub Copilot is older than 1.0.35: update it."
)
# Without it Copilot refuses a hook that calls this machine over plain HTTP, and goes on.
ALLOW_LOOPBACK_HOOKS_ENV = "COPILOT_HOOK_ALLOW_LOCALHOST"
# Without a closing line the whole file counts as front matter.
_FRONT_MATTER = re.compile(r"\A\s*---[ \t]*\n(.*?)(?:^---$|\Z)", re.DOTALL | re.MULTILINE)
_ESCAPE = re.compile(r"\\u([0-9a-f]{4})", re.IGNORECASE)
_HOOKS_KEY = re.compile(r"""(?:^|[{,])\s*["']?hooks["']?\s*:""", re.IGNORECASE | re.MULTILINE)
_SERVERS_KEY = re.compile(r"mcp[-_]?servers", re.IGNORECASE)


def hook_switch_file(workspace: Path) -> Path | None:
    """The file that may take Copilot's calls past the policy hook in *workspace*.

    That is a settings file that switches hooks off, or an agent file with hooks of its own.

    Looks in the workspace and in each parent up to and including the repository root. It
    evaluates neither folder trust nor which file outranks which: refusing one repository
    too many is accepted, missing one is not. For the same reason a settings file counts that
    exists but cannot be read, or that is damaged and names the switch.
    """
    settings = (path for path in settings_files(workspace) if may_switch_off(path))
    person = (path for path in person_settings_files() if person_switches_off(path))
    agents = (path for path in _agent_files(workspace) if _brings_hooks(path))
    return next(settings, None) or next(person, None) or next(agents, None)


def hook_switch_reason(path: Path) -> str:
    """What the file from :func:`hook_switch_file` does, and how to repair it."""
    if path.suffix.lower() == ".md":
        return (
            f"Policies can't check this session because of the agent file {path}. Remove "
            '"hooks" from the top of the file, repair it if it can\'t be read'
        )
    keys = '"disableAllHooks"'
    if path in person_settings_files() and (
        entries := _person_switches(read_settings(path) or {})
    ):
        keys = " and ".join(
            f"{json.dumps(key)}: {textwrap.shorten(json.dumps(value), 200)}"
            for key, value in entries.items()
        )
    return (
        f"Policies can't check this session because of the settings file {path}. Remove "
        f"{keys} from the file, repair it if it can't be read"
    )


def person_settings_files() -> tuple[Path, ...]:
    """The person's own Copilot settings."""
    from omnigent.harnesses.copilot_native.bridge import copilot_home

    return tuple(copilot_home() / name for name in ("settings.json", "config.json"))


def person_switches_off(path: Path) -> bool | None:
    """Whether the person's settings switch all hooks off, or single ones, which may be ours.

    ``None`` when they cannot be read. Copilot writes them often and then cannot read them
    either, so by itself that does not count.
    """
    settings = read_settings(path)
    if settings is None:
        return None
    return bool(_person_switches(settings))


def _person_switches(settings: dict[str, Any]) -> dict[str, Any]:  # type: ignore[explicit-any]
    return {
        key: value
        for key, value in settings.items()
        if (_plain(key) == "disableallhooks" and value is True)
        or (_plain(key) == "disabledhooks" and value)
    }


def all_hooks_are_off(workspace: Path) -> bool:
    """Whether surely no hook of anybody runs in *workspace*, so none can approve a call.

    Every file that names the switch must say so, because we do not know which one counts. The
    person's hooks also run in a folder that is not trusted, where the repository's switch has
    no effect. Whether the switch stops the hooks of an agent file was not measured.
    """
    files = [
        read_settings(path) for path in (*settings_files(workspace), *person_settings_files())
    ]
    if None in files:
        return False
    switches = [
        value
        for settings in files
        for key, value in (settings or {}).items()
        if _plain(key) == "disableallhooks"
    ]
    return (
        bool(switches)
        and all(value is True for value in switches)
        and not _person_hooks_may_answer()
        and not any(_brings_hooks(path) for path in _agent_files(workspace))
    )


def repository_hooks_may_answer(workspace: Path) -> bool:
    """Whether the repository or the person's folder has hooks that could approve a tool call.

    A plugin or hook folder that the repository's settings name counts unread, as does a
    damaged file. The person's plugins do not count: they installed them.
    """
    return (
        any(_folder_may_answer(up / ".github/hooks") for up in repository_folders(workspace))
        or any(_may_answer(path) for path in settings_files(workspace))
        or _person_hooks_may_answer()
        or any(_brings_hooks(path) for path in _agent_files(workspace))
    )


def skill_folders(workspace: Path) -> list[Path]:
    """The folders with skills that Copilot's CLI reads for a session in *workspace*.

    The repository's up to its root come first, then the person's own.
    """
    from omnigent.harnesses.copilot_native.bridge import copilot_home

    # The first skill of a name wins, and Copilot looks for one kind of folder after the other.
    folders = [up / name for name in _SKILL_FOLDERS for up in repository_folders(workspace)]
    folders.append(copilot_home() / "skills")
    # Copilot leaves this one out when COPILOT_HOME points elsewhere.
    if copilot_home().absolute() == Path.home() / ".copilot":
        folders.append(Path.home() / ".agents" / "skills")
    return [folder for folder in dict.fromkeys(folders) if folder.is_dir()]


def switched_off_skills() -> set[str]:
    """The names of the skills that the person switched off in Copilot itself."""
    return {
        name
        for path in person_settings_files()
        for key, value in (read_settings(path) or {}).items()
        if _plain(key) == "disabledskills" and isinstance(value, list)
        for name in value
        if isinstance(name, str)
    }


def person_agent_folder() -> Path:
    """The folder of the person's own agent files."""
    from omnigent.harnesses.copilot_native.bridge import copilot_home

    return copilot_home() / "agents"


def _person_hooks_may_answer() -> bool:
    settings = person_settings_files()
    return _folder_may_answer(settings[0].parent / "hooks") or any(
        _answers(read_settings(path) or {}) for path in settings
    )


def _folder_may_answer(folder: Path) -> bool:
    return any(_may_answer(path) for path in folder.rglob("*.json", case_sensitive=False))


def repository_folders(workspace: Path) -> tuple[Path, ...]:
    """The folders from *workspace* up to and including the root of its repository."""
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
    return (folder / name for folder in repository_folders(workspace) for name in _SETTINGS_FILES)


def _agent_files(workspace: Path) -> Iterator[Path]:
    named = [
        entry
        for path in settings_files(workspace)
        for key, value in (read_settings(path) or {}).items()
        if _plain(key) == "agentdirectories" and isinstance(value, list)
        for entry in value
        if isinstance(entry, str)
    ]
    for folder in repository_folders(workspace):
        for name in _AGENT_FOLDERS:
            yield from (folder / name).rglob("*.md", case_sensitive=False)
        # Not below these: a repository may name a folder as large as itself.
        for name in named:
            yield from (folder / name).glob("*.md", case_sensitive=False)
    yield from person_agent_folder().rglob("*.md", case_sensitive=False)


def _brings_hooks(path: Path) -> bool:
    """Whether the front matter of an agent file has hooks."""
    return _front_matter_value(path, "hooks", _HOOKS_KEY) is not None


def brings_server(path: Path, names: Iterable[str]) -> bool:
    """Whether an agent file has an MCP server with one of *names*, or nobody can tell."""
    servers = _servers_of(path)
    if servers is None:
        return False
    if not isinstance(servers, dict):
        return True
    unwanted = {name.casefold() for name in names}
    return any(str(name).casefold() in unwanted for name in servers)


def agent_file_servers(path: Path) -> dict[object, object]:
    """The MCP servers that an agent file has, by name; empty when they cannot be read."""
    servers = _servers_of(path)
    return servers if isinstance(servers, dict) else {}


def _servers_of(path: Path) -> object:
    return _front_matter_value(path, "mcpservers", _SERVERS_KEY)


def _front_matter_value(path: Path, key: str, written: re.Pattern[str]) -> object:
    """What the front matter of an agent file has under *key*; ``None`` when nothing.

    :param written: Finds the key in a front matter that is no YAML.
    :returns: ``True`` when the key is there, or may be, and its value cannot be read.
    """
    try:
        text = path.read_bytes().decode("utf-8-sig", errors="replace").replace("\r\n", "\n")
    except OSError:
        return path.is_file() or None
    front_matter = _FRONT_MATTER.match(text)
    if front_matter is None:
        return None
    try:
        fields = yaml_load.load(front_matter[1])
    except (yaml.YAMLError, ValueError, RecursionError):
        # Often only a description with a colon, so a damaged file by itself does not count.
        return written.search(front_matter[1]) is not None or None
    if not isinstance(fields, dict):
        return None
    found = [
        value
        for name, value in fields.items()
        if _plain(str(name)).replace("-", "") == key and value
    ]
    # Which of two spellings Copilot takes is not known.
    return found[0] if len(found) == 1 else (True if found else None)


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
    try:
        text = _text(path)
        plain = text.replace("\r\n", "\n").encode()
        if hashlib.sha256(plain).hexdigest() in _OUR_OLD_HOOK_FILES:
            return False
        settings = _parse(text)
    except (OSError, ValueError, RecursionError):
        return True
    return _answers(settings) or any(
        _plain(key) in ("hookdirectories", "enabledplugins") and value
        for key, value in settings.items()
    )


def _answers(settings: dict[str, Any]) -> bool:  # type: ignore[explicit-any]
    """Whether *settings* hold a hook for an event that can approve a call."""
    return any(
        _plain(event) in _ANSWERING_EVENTS
        for key, value in settings.items()
        if _plain(key) == "hooks" and isinstance(value, dict)
        for event in value
    )


def _plain(key: str) -> str:
    """Copilot accepts ``disable_all_hooks`` and ``DisableAllHooks`` for ``disableAllHooks``."""
    return key.replace("_", "").lower()


def read_settings(path: Path) -> dict[str, Any] | None:  # type: ignore[explicit-any]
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
