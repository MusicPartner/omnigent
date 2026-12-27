"""A private harness config directory for a project-routed native session.

A routed session must not see the user's own sign-in, so it gets its own
config directory: Claude's ``CLAUDE_CONFIG_DIR``, or the Codex session home the
harness already stages. The user's non-secret settings (permissions, plugins,
user MCP servers, instructions) are carried over; credential files and endpoint
or provider overrides never are.
The directories are owner-only.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import stat
from collections.abc import Callable, Iterable, Mapping
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Any

from omnigent.inner.windows_links import is_link, remove_link
from omnigent.inner.windows_private_path import protect_private_path
from omnigent.project_connections import CLAUDE_ENDPOINT_ENV

CLAUDE_CONFIG_DIR_NAME = "claude-config"

# Credential stores a routed session must not inherit.
_CODEX_CREDENTIAL_FILES = ("auth.json", ".credentials.json", "memories_1.sqlite")
_CLAUDE_CREDENTIAL_FILES = (".credentials.json", "credentials.json")

# User instructions, commands, agents, skills and plugins, carried over as they are.
_CLAUDE_CARRIED_ENTRIES = (
    "CLAUDE.md",
    "commands",
    "agents",
    "skills",
    "plugins",
    "keybindings.json",
)
# What an earlier launch copied here, as paths below the private directory.
_CARRIED_LIST = ".omnigent-carried.json"
# Settings that run a program to obtain a credential, or pin the login.
_CLAUDE_SETTINGS_CREDENTIAL_KEYS = (
    "apiKeyHelper",
    "awsAuthRefresh",
    "awsCredentialExport",
    "otelHeadersHelper",
    "forceLoginMethod",
    "forceLoginOrgUUID",
)
_SECRET_ENV_MARKERS = ("KEY", "TOKEN", "SECRET", "PASSWORD", "CREDENTIAL")
# The user-level ``.claude.json`` also holds the account; carry only these.
_CLAUDE_GLOBAL_KEYS = ("mcpServers", "projects", "hasCompletedOnboarding", "theme")


def drop_codex_credential_files(codex_home: Path) -> None:
    """Remove the credential stores a session home links to the user's own.

    Only the links in the session home go; the user's files stay.

    :param codex_home: The session's private ``CODEX_HOME``.
    """
    for name in _CODEX_CREDENTIAL_FILES:
        (codex_home / name).unlink(missing_ok=True)


def _read_json_object(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _without_credentials(settings: Mapping[str, Any]) -> dict[str, Any]:
    kept = {k: v for k, v in settings.items() if k not in _CLAUDE_SETTINGS_CREDENTIAL_KEYS}
    env = kept.get("env")
    if isinstance(env, dict):
        kept["env"] = {
            name: value
            for name, value in env.items()
            if not any(marker in str(name).upper() for marker in _SECRET_ENV_MARKERS)
            and name not in CLAUDE_ENDPOINT_ENV
        }
    return kept


def _write_private_json(path: Path, value: Mapping[str, Any]) -> None:
    # Replaced, not written through: the old file can be a link to one outside the directory.
    _remove_file(path)
    path.write_text(json.dumps(value, indent=2), encoding="utf-8")


def own_folder(path: Path) -> Path:
    """Make *path* a real folder: the session can have swapped it for a link that leads out."""
    if is_link(path):
        remove_link(path)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


def default_claude_config_source() -> Path:
    """The user's Claude config directory: ``CLAUDE_CONFIG_DIR``, else ``~/.claude``."""
    configured = os.environ.get("CLAUDE_CONFIG_DIR")
    return Path(configured).expanduser() if configured else Path.home() / ".claude"


def _remove_file(path: str | Path) -> None:
    """Delete a file or a link itself; a missing one is fine."""
    with contextlib.suppress(FileNotFoundError):
        try:
            os.unlink(path)
        except PermissionError:
            # Windows does not delete a read-only file, such as a Git object.
            os.chmod(path, stat.S_IREAD | stat.S_IWRITE)
            os.unlink(path)


def _remove_carried(target: Path, names: Iterable[str]) -> None:
    """Delete earlier copies from *target*, never through a link that leads out of it.

    The session can write the list of copies and swap a folder for a link meanwhile, so
    each folder is held open on the way down.
    """
    from omnigent.inner.os_env import _delete_beneath

    for name in names:
        parts = Path(name).parts
        if (
            not parts
            or parts[0] not in (*_CLAUDE_CARRIED_ENTRIES, "settings.json")
            or ".." in parts
            or target.joinpath(*parts).is_dir()
        ):
            continue
        with contextlib.suppress(FileNotFoundError, NotADirectoryError):
            _delete_beneath(target, parts[:-1], parts[-1], recursive=False)
        for depth in range(len(parts) - 1, 0, -1):
            # Fails, and so stays, while anything is left in it.
            with contextlib.suppress(OSError):
                _delete_beneath(target, parts[: depth - 1], parts[depth - 1], recursive=False)


def _copy_carried(source: str, target: str) -> str:
    """Copy one file into a config directory that a launch may already have filled."""
    # Replaced, not written through: the old file can be a link to one outside the directory.
    _remove_file(target)
    try:
        return shutil.copy2(source, target)
    except FileNotFoundError:
        # Another Claude session's temporary file can be gone before its turn comes.
        if os.path.exists(source):
            raise
        return target


def _copy_folder(
    source: str,
    target: str,
    copy_file: Callable[[str, str], str],
    pool: ThreadPoolExecutor,
    copies: list[Future[str]],
) -> None:
    """Queue a copy of one folder without credential files; the copy queues its subfolders.

    :param copy_file: Copies one file, given its source and target path.
    :param copies: Collects the queued copies.
    """
    skip_credentials = shutil.ignore_patterns(*_CLAUDE_CREDENTIAL_FILES)

    def queue_subfolders(folder: str, names: list[str]) -> set[str]:
        skipped = set(skip_credentials(folder, names))
        folders = {name for name in names if os.path.isdir(os.path.join(folder, name))}
        for name in folders - skipped:
            # Made now: the copy ends by giving this folder its mode, which can be read-only.
            own_folder(Path(target, name))
            _copy_folder(
                os.path.join(folder, name), os.path.join(target, name), copy_file, pool, copies
            )
        return skipped | folders

    copies.append(
        pool.submit(
            shutil.copytree,
            source,
            target,
            ignore=queue_subfolders,
            copy_function=copy_file,
            dirs_exist_ok=True,
        )
    )


def prepare_claude_config_dir(target: Path, source: Path) -> Path:
    """Create or refresh a private Claude config directory from the user's own.

    Carries instructions, commands, agents, skills, plugins, the settings file
    (minus credential helpers, secret ``env`` entries and endpoint overrides) and
    the user-level MCP servers. Never copies ``.credentials.json`` or the account
    in ``.claude.json``. State Claude wrote into *target* (trust, onboarding) is kept.

    The files copied are listed in *target*; a later call removes those whose
    source is gone, and no other file.

    :param target: The private directory, e.g. ``<bridge_dir>/claude-config``.
    :param source: The user's Claude config directory.
    :returns: *target*.
    """
    protect_private_path(own_folder(target), directory=True)
    listing = target / _CARRIED_LIST
    listed = _read_json_object(listing).get("files")
    earlier = (
        {name for name in listed if isinstance(name, str)} if isinstance(listed, list) else set()
    )
    copied = {name for name in earlier if (source / name).is_file()}
    _remove_carried(target, earlier - copied)

    def copy_listed(entry: str, destination: str) -> str:
        copied.add(Path(destination).relative_to(target).as_posix())
        return _copy_carried(entry, destination)

    # A plugin cache has thousands of small files, which Windows takes milliseconds each to
    # copy. Links would be quicker still, but a write through one reaches the other copies.
    with ThreadPoolExecutor() as pool:
        copies: list[Future[str]] = []
        for name in _CLAUDE_CARRIED_ENTRIES:
            entry = source / name
            if entry.is_dir():
                folder = str(own_folder(target / name))
                _copy_folder(str(entry), folder, copy_listed, pool, copies)
            elif entry.is_file():
                copy_listed(str(entry), str(target / name))
        # A folder adds its subfolders before it is done, so this reaches all of them.
        for copy in copies:
            copy.result()
    settings = _read_json_object(source / "settings.json")
    if settings:
        _write_private_json(target / "settings.json", _without_credentials(settings))
        copied.add("settings.json")
    if copied:
        _write_private_json(listing, {"files": sorted(copied)})
    else:
        _remove_file(listing)
    # Claude keeps the user-level state beside the config dir, or in the home directory.
    global_source = source / ".claude.json"
    if os.environ.get("CLAUDE_CONFIG_DIR") is None and source == Path.home() / ".claude":
        global_source = Path.home() / ".claude.json"
    carried = {
        key: value
        for key, value in _read_json_object(global_source).items()
        if key in _CLAUDE_GLOBAL_KEYS
    }
    existing = _read_json_object(target / ".claude.json")
    if carried or existing:
        _write_private_json(target / ".claude.json", {**carried, **existing})
    return target


def claude_config_dir_env(bridge_dir: Path, source: Path | None = None) -> dict[str, str]:
    """The environment that points a routed Claude session at its private config directory.

    :param bridge_dir: The session's bridge directory.
    :param source: The user's Claude config directory; the default one when ``None``.
    """
    target = prepare_claude_config_dir(
        bridge_dir / CLAUDE_CONFIG_DIR_NAME, source or default_claude_config_source()
    )
    return {"CLAUDE_CONFIG_DIR": str(target)}
