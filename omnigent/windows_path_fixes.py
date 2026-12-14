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
from typing import Any

from omnigent._platform import IS_WINDOWS, default_shell_argv
from omnigent.inner import windows_links

# Longest directory CreateProcess accepts as a child's cwd (measured: 258 works, 259 fails).
MAX_WORKSPACE_PATH_LENGTH = 258

_WINDOWS_INVALID_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*]')
_DEFAULT_POSIX_TMPDIR = "/tmp"
_EXTENDED_PATH_PREFIX = "\\\\?\\"


def wrap_workspace_relative_path(original: Callable[[str], str]) -> Callable[[str], str]:
    """Refuse drive and UNC paths, and give the rest "/" separators, on Windows.

    ``isabs`` is False for a drive-relative ``C:name``, so upstream accepts it,
    and joining it onto the workspace root names a file in that drive's
    current directory instead. A path with a drive, UNC share or root is never
    workspace-relative, so it is refused before anything joins it.

    ``normpath`` treats "/" and "\\" alike on Windows and returns "\\"; the
    traversal checks run on that normalized path first, so swapping the
    separator afterwards names the same confined path.

    :raises InvalidPath: For a path with a drive, UNC share or root.
    """
    if not IS_WINDOWS:
        return original

    def refuse_rooted(path: str) -> None:
        drive, root, _ = ntpath.splitroot(path)
        if drive or root:
            from omnigent.entities.environment_filesystem import InvalidPath

            raise InvalidPath("Absolute paths are not allowed")

    @functools.wraps(original)
    def wrapper(relative_path: str) -> str:
        refuse_rooted(relative_path)
        validated = original(relative_path)
        refuse_rooted(validated)  # "a/../C:x" normalizes to "C:x"
        return validated.replace("\\", "/")

    return wrapper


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


_FILE_APPEND_DATA = 0x0004
_FILE_READ_ATTRIBUTES = 0x0080
_SYNCHRONIZE = 0x00100000


def open_append_only(path: os.PathLike[str] | str) -> Any:
    """Open an existing file as an unbuffered binary handle whose writes always append.

    The access mask grants ``FILE_APPEND_DATA`` without ``FILE_WRITE_DATA``, so Windows
    itself writes at the end of the file. A plain ``"ab"`` handle only appends inside
    the process that opened it: a child that inherits it as stdout writes at the
    handle's own offset, over lines another handle appended meanwhile.
    """
    import ctypes
    import msvcrt
    from ctypes import wintypes

    from omnigent.windows_reparse import OPEN_EXISTING, SHARE_READ_WRITE, kernel32

    kernel = kernel32()
    kernel.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    kernel.CreateFileW.restype = wintypes.HANDLE
    access = _FILE_APPEND_DATA | _FILE_READ_ATTRIBUTES | _SYNCHRONIZE
    handle = kernel.CreateFileW(
        os.fspath(path), access, SHARE_READ_WRITE, None, OPEN_EXISTING, 0, None
    )
    if handle in (None, ctypes.c_void_p(-1).value):
        error = ctypes.WinError(ctypes.get_last_error())  # type: ignore[attr-defined]
        error.filename = os.fspath(path)
        raise error
    flags = os.O_WRONLY | os.O_APPEND | os.O_BINARY  # type: ignore[attr-defined]
    try:
        fd = msvcrt.open_osfhandle(handle, flags)  # type: ignore[attr-defined]
    except OSError:
        kernel.CloseHandle(wintypes.HANDLE(handle))
        raise
    return open(fd, "ab", buffering=0)


def wrap_open_process_log_file(original: Callable[..., Any]) -> Callable[..., Any]:
    """Hand children an append-only process log handle so their output never overwrites it.

    A child process writes its stdout/stderr through the handle the parent passes and
    its log records through its own appending file handler on the same path. Installed on
    every platform so importers bind one function; POSIX keeps upstream's handle.
    """

    @functools.wraps(original)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        path, handle = original(*args, **kwargs)
        if not IS_WINDOWS:
            return path, handle
        handle.close()
        return path, open_append_only(path)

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

    def __init__(self, rewrite: Callable[[list[str]], list[str]]) -> None:
        self._rewrite = rewrite

    def __getattr__(self, name: str) -> Any:
        return getattr(subprocess, name)

    def run(self, args: Any, *popenargs: Any, **kwargs: Any) -> Any:
        if isinstance(args, list | tuple):
            args = self._rewrite(list(args))
        return subprocess.run(args, *popenargs, **kwargs)


def _windows_shell_argv(argv: list[str]) -> list[str]:
    if IS_WINDOWS and len(argv) == 3 and argv[:2] == ["/bin/sh", "-c"]:
        return default_shell_argv(argv[2])
    return argv


def _windows_git_hooks_path(argv: list[str]) -> list[str]:
    return [_windows_hooks_path_setting(item) for item in argv]


def _windows_hooks_path_setting(setting: str) -> str:
    return f"core.hooksPath={os.devnull}" if setting == "core.hooksPath=/dev/null" else setting


def _proxy_module_subprocess(
    original: Callable[..., Any], module: Any, rewrite: Callable[[list[str]], list[str]]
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
