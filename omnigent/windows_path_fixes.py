"""Windows path fixes: workspace length, log file names, temp dir defaults, shell argv."""

from __future__ import annotations

import dataclasses
import functools
import ntpath
import os
import re
import subprocess
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from omnigent._platform import IS_WINDOWS
from omnigent.inner import windows_links
from omnigent.windows_exec import path_only_cmd_argv
from omnigent.windows_paths import is_dos_device_name

# Longest directory CreateProcess accepts as a child's cwd (measured: 258 works, 259 fails).
MAX_WORKSPACE_PATH_LENGTH = 258

_WINDOWS_INVALID_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*]')
_DEFAULT_POSIX_TMPDIR = "/tmp"
_EXTENDED_PATH_PREFIX = "\\\\?\\"
# ``sqlite:///$HOME/...`` in Git Bash, where $HOME is ``/c/Users/...``.
_GIT_BASH_SQLITE_PATH = re.compile(r"(sqlite(?:\+\w+)?:///)/([A-Za-z])/")


def wrap_workspace_relative_path(original: Callable[[str], str]) -> Callable[[str], str]:
    """Refuse rooted paths and DOS devices, and use "/" separators on Windows.

    ``isabs`` is False for a drive-relative ``C:name``, so upstream accepts it,
    and joining it onto the workspace root names a file in that drive's
    current directory instead. A path with a drive, UNC share or root is never
    workspace-relative, so it is refused before anything joins it.

    ``normpath`` treats "/" and "\\" alike on Windows and returns "\\"; the
    traversal checks run on that normalized path first, so swapping the
    separator afterwards names the same path. Callers check for resolution
    outside the root separately; a concurrent junction swap can still redirect
    a later access.

    :raises InvalidPath: For a path with a drive, UNC share, root or DOS device.
    """
    if not IS_WINDOWS:
        return original

    from omnigent.entities.environment_filesystem import InvalidPath

    def refuse_rooted(path: str) -> None:
        drive, root, _ = ntpath.splitroot(path)
        if drive or root:
            raise InvalidPath("Absolute paths are not allowed")

    @functools.wraps(original)
    def wrapper(relative_path: str) -> str:
        refuse_rooted(relative_path)
        if any(is_dos_device_name(part) for part in relative_path.replace("\\", "/").split("/")):
            raise InvalidPath("DOS device names are not allowed")
        validated = original(relative_path)
        refuse_rooted(validated)  # "a/../C:x" normalizes to "C:x"
        return validated.replace("\\", "/")

    return wrapper


def wrap_contained_realpath(
    original: Callable[[str, str], str | None],
) -> Callable[[str, str], str | None]:
    """Return a drive or share root with its separator, as POSIX returns ``/``.

    Upstream strips the trailing separator after its containment check. That turns
    ``D:\\`` into ``D:``, which Windows reads as the current folder on that drive.
    """

    @functools.wraps(original)
    def contained_realpath(candidate: str, prefix: str) -> str | None:
        contained = original(candidate, prefix)
        if contained and ntpath.splitdrive(contained)[0] == contained:
            return contained + ntpath.sep
        return contained

    return contained_realpath


def wrap_write_route(
    original: Callable[[Any, str], tuple[str, Path | None]],
) -> Callable[[Any, str], tuple[str, Path | None]]:
    """Refuse a whole drive or share as the target of a write, edit or delete.

    ``rm -rf /`` is refused by ``rm`` itself; ``rm -rf D:\\`` is not.

    :raises InvalidPath: When the path resolves to a drive or share root.
    """
    from omnigent.entities.environment_filesystem import InvalidPath

    @functools.wraps(original)
    def _write_route(self: Any, path: str) -> tuple[str, Path | None]:
        target, direct = original(self, path)
        drive, root, tail = ntpath.splitroot(target)
        # "...", " " and "::$INDEX_ALLOCATION" are other names for the root itself.
        if drive and root and not tail.split(":")[0].strip(". "):
            raise InvalidPath("Cannot change or delete the root of a drive or share")
        return target, direct

    return _write_route


def wrap_validate_workspace(original: Callable[..., Any]) -> Callable[..., Any]:
    """Reject a Windows workspace the runner could not spawn with as its cwd."""

    @functools.wraps(original)
    async def wrapper(*args: Any, **kwargs: Any) -> str:
        canonical: str = await original(*args, **kwargs)
        from omnigent.server.routes import _workspace_validation as validation

        is_windows_path = validation._is_windows_absolute_path(
            canonical
        ) or validation._is_unc_path(canonical)
        length = len(canonical.removeprefix(_EXTENDED_PATH_PREFIX).rstrip("\\/"))
        if is_windows_path and length > MAX_WORKSPACE_PATH_LENGTH:
            raise validation.WorkspaceValidationError(
                f"Workspace path is {length} characters long; Windows can start a process "
                f"in a directory of at most {MAX_WORKSPACE_PATH_LENGTH} characters. "
                "Choose a shorter workspace path."
            )
        return canonical

    return wrapper


def safe_log_prefix(prefix: str | None) -> str | None:
    """Replace characters Windows filenames cannot hold (``:`` would open a data stream)."""
    return None if prefix is None else _WINDOWS_INVALID_FILENAME_CHARS.sub("_", prefix)


def wrap_create_process_log_path(original: Callable[..., Any]) -> Callable[..., Any]:
    """Sanitize the log file prefix, e.g. ``acp:copilot-cli-`` -> ``acp_copilot-cli-``."""

    @functools.wraps(original)
    def wrapper(destination: str, **kwargs: Any) -> Any:
        if "prefix" in kwargs:
            kwargs["prefix"] = safe_log_prefix(kwargs["prefix"])
        return original(destination, **kwargs)

    return wrapper


def _replace_posix_tmpdir(value: Any) -> None:
    """Swap an env ``TMPDIR`` of ``/tmp`` for the Windows temp dir, in place."""
    if isinstance(value, dict):
        if value.get("TMPDIR") == _DEFAULT_POSIX_TMPDIR:
            value["TMPDIR"] = tempfile.gettempdir()
        for child in value.values():
            _replace_posix_tmpdir(child)
    elif isinstance(value, list):
        for child in value:
            _replace_posix_tmpdir(child)


def wrap_windows_tmpdir(original: Callable[..., Any]) -> Callable[..., Any]:
    """Wrap an MCP config builder so a relay child never gets ``TMPDIR=/tmp`` on Windows."""

    @functools.wraps(original)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        result = original(*args, **kwargs)
        if IS_WINDOWS:
            _replace_posix_tmpdir(result)
        return result

    return wrapper


class _ArgvRewritingSubprocess:
    """A module-level ``subprocess`` stand-in whose ``run`` rewrites the argv first."""

    def __init__(self, rewrite: Callable[[list[str]], list[str] | str]) -> None:
        self._rewrite = rewrite

    def __getattr__(self, name: str) -> Any:
        return getattr(subprocess, name)

    def run(self, args: Any, *popenargs: Any, **kwargs: Any) -> Any:
        if isinstance(args, list | tuple):
            args = self._rewrite(list(args))
        return subprocess.run(args, *popenargs, **kwargs)


def wrap_server_configuration(
    original: Callable[..., dict[str, Any]],
) -> Callable[..., dict[str, Any]]:
    """Read a Git Bash path in a SQLite address as the drive path it names.

    Git Bash rewrites ``/c/Users`` only in arguments that are plain paths. Left as is,
    Windows opens ``c\\Users\\...`` at the root of the current drive.
    """
    if not IS_WINDOWS:
        return original

    @functools.wraps(original)
    def wrapper(*args: Any, **kwargs: Any) -> dict[str, Any]:
        resolved = original(*args, **kwargs)
        for key in ("database_uri", "conversation_database_uri"):
            if resolved[key]:
                resolved[key] = _GIT_BASH_SQLITE_PATH.sub(r"\1\2:/", resolved[key], count=1)
        return resolved

    return wrapper


def wrap_build_wheels(original: Callable[..., None], module: Any) -> Callable[..., None]:
    """Default the wheel tarball and build log to the Windows temp dir, not ``/tmp``."""
    if not IS_WINDOWS:
        return original

    @functools.wraps(original)
    def wrapper(*args: Any, **kwargs: Any) -> None:
        for name, default in (
            ("tgz_path", module.DEFAULT_WHEELS_TGZ),
            ("build_log", module.DEFAULT_BUILD_LOG),
        ):
            kwargs.setdefault(name, Path(tempfile.gettempdir()) / Path(default).name)
        original(*args, **kwargs)

    return wrapper


def _windows_shell_argv(argv: list[str]) -> list[str] | str:
    if IS_WINDOWS and len(argv) == 3 and argv[:2] == ["/bin/sh", "-c"]:
        # One string: in a list, the command's double quotes become ``\"``, which cmd cannot read.
        [cmd, _, command] = path_only_cmd_argv(argv[2])
        return f'"{cmd}" /s /c "{command}"'
    return argv


def wrap_model_listing_shell(
    original: Callable[[str], list[str]],
) -> Callable[[str], list[str] | str]:
    """Hand cmd the model catalog's ``auth_command`` the way a Bedrock one runs."""

    @functools.wraps(original)
    def default_shell_argv(command: str) -> list[str] | str:
        return _windows_shell_argv(["/bin/sh", "-c", command])

    return default_shell_argv


def _windows_git_hooks_path(argv: list[str]) -> list[str]:
    return [_windows_hooks_path_setting(item) for item in argv]


def _windows_hooks_path_setting(setting: str) -> str:
    return f"core.hooksPath={os.devnull}" if setting == "core.hooksPath=/dev/null" else setting


def _proxy_module_subprocess(
    original: Callable[..., Any], module: Any, rewrite: Callable[[list[str]], list[str] | str]
) -> Callable[..., Any]:
    module.subprocess = _ArgvRewritingSubprocess(rewrite)
    return functools.wraps(original)(lambda *args, **kwargs: original(*args, **kwargs))


def wrap_bedrock_auth_shell(original: Callable[..., Any], module: Any) -> Callable[..., Any]:
    """Run a Bedrock ``auth_command`` through the Windows shell instead of ``/bin/sh``."""
    return _proxy_module_subprocess(original, module, _windows_shell_argv)


def wrap_git_clone_hooks_path(original: Callable[..., Any], module: Any) -> Callable[..., Any]:
    """Point the clone's ``core.hooksPath`` at the platform null device."""
    return _proxy_module_subprocess(original, module, _windows_git_hooks_path)


def git_fixed_configuration(configuration: tuple[str, ...]) -> tuple[str, ...]:
    """Return git's fixed ``-c`` settings with ``core.hooksPath`` on the null device."""
    return tuple(_windows_hooks_path_setting(setting) for setting in configuration)


def git_local_read_configuration(
    configuration: tuple[tuple[str, str], ...],
) -> tuple[tuple[str, str], ...]:
    """Return git's ``(key, value)`` settings with ``core.hooksPath`` on the null device."""
    return tuple(
        (key, os.devnull if (key, value) == ("core.hooksPath", "/dev/null") else value)
        for key, value in configuration
    )


def wrap_update_latest_link(original: Callable[..., Any]) -> Callable[..., Any]:
    """Fall back to a hard link when ``latest-cli.log`` cannot be a symlink."""

    @functools.wraps(original)
    def wrapper(log_dir: Any, log_path: Any) -> None:
        original(log_dir, log_path)
        if IS_WINDOWS:
            windows_links.link_entry(log_dir / "latest-cli.log", log_path)

    return wrapper


def wrap_native_worktree_root(original: Callable[..., str]) -> Callable[..., str]:
    """Return the main work tree with native separators; git reports ``C:/...``."""

    @functools.wraps(original)
    def wrapper(*args: Any, **kwargs: Any) -> str:
        root = original(*args, **kwargs)
        return os.path.normpath(root) if IS_WINDOWS else root

    return wrapper


def wrap_native_worktree_list(original: Callable[..., list[Any]]) -> Callable[..., list[Any]]:
    """List worktrees with native paths, matching what ``create_worktree`` returns."""

    @functools.wraps(original)
    def wrapper(*args: Any, **kwargs: Any) -> list[Any]:
        worktrees = original(*args, **kwargs)
        if not IS_WINDOWS:
            return worktrees
        return [
            dataclasses.replace(worktree, path=os.path.normpath(worktree.path))
            for worktree in worktrees
        ]

    return wrapper


def wrap_skill_resource_paths(original: Callable[..., list[str]]) -> Callable[..., list[str]]:
    """Report skill resource paths with ``/`` separators, as ``read_skill_file`` documents."""

    @functools.wraps(original)
    def wrapper(skill: Any) -> list[str]:
        resources = original(skill)
        if not IS_WINDOWS:
            return resources
        # Windows file names cannot contain a backslash, so every one is a separator.
        return [path.replace("\\", "/") for path in resources]

    return wrapper


def wrap_spa_static_get_response(original: Callable[..., Any]) -> Callable[..., Any]:
    """Give the web UI mount URL-style paths; Starlette hands it OS separators.

    ``StaticFiles.get_path`` joins the route with ``os.path.join``, so on Windows the
    mount sees ``v1\\nope``. Its API-namespace 404, SPA fallback and ``assets/`` cache
    policy all split on ``/``: an unknown ``/v1`` route answered the HTML shell with 200
    and hashed assets lost their immutable caching. Starlette has already removed ``..``
    and still confines the lookup to the dist directory, so only the separators change.
    """

    @functools.wraps(original)
    async def get_response(self: Any, path: str, scope: Any) -> Any:
        if IS_WINDOWS:
            path = path.replace("\\", "/")
        return await original(self, path, scope)

    return get_response
