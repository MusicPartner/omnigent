"""Windows probe transport, absolute-path rule and no-follow reads for environment files."""

from __future__ import annotations

import functools
import os
import stat
import sys
from pathlib import Path
from typing import Any

from omnigent.runner.python_probe import ScriptCommand, windows_python_argv
from omnigent.windows_reparse import (
    FILE_READ_ATTRIBUTES,
    GENERIC_READ,
    hold_directories,
    is_plain_name,
    is_reparse_stat,
    open_beneath,
)
from omnigent.windows_rooted_paths import has_drive_or_root, is_qualified_path


def _probe_argv(script: str) -> list[str]:
    argv = windows_python_argv(sys.executable, script)
    # Isolated mode keeps workspace files from shadowing stdlib modules.
    argv[1:1] = ["-I", "-X", "utf8"]
    return argv


def run_python_probe(module: Any) -> Any:
    """Build ``CallerProcessFilesystem._run_python_probe`` bound to *module*.

    Windows runs the interpreter by argv; other platforms keep the shell command.
    """

    async def _run_python_probe(self: Any, script: str) -> Any:
        """Run Python inside the environment, avoiding Windows shell quoting.

        :param script: Python source for the filesystem operation.
        :returns: The helper's command result.
        """
        if module.IS_WINDOWS:
            return await module._run_os_env_async(self._os_env.launch_command, _probe_argv(script))
        return await module._run_os_env_async(
            self._os_env.shell, module._python_script_command(script)
        )

    return _run_python_probe


def wrap_run_os_env_async(original: Any, module: Any) -> Any:
    """Run a marked filesystem probe by argv on Windows instead of through the shell."""

    @functools.wraps(original)
    async def _run_os_env_async(method: Any, *args: Any, **kwargs: Any) -> Any:
        if module.IS_WINDOWS and args and isinstance(args[0], ScriptCommand):
            launch = getattr(getattr(method, "__self__", None), "launch_command", None)
            if launch is not None:
                return await original(launch, _probe_argv(args[0].script))
        return await original(method, *args, **kwargs)

    return _run_os_env_async


def wrap_is_absolute_request(original: Any, module: Any) -> Any:
    """Treat a full Windows drive path (``C:\\x``) or UNC share path as absolute.

    Only those take the browse route. ``C:x``, ``C:``, ``/x``, ``\\x`` and the
    ``\\\\?\\`` and ``\\\\.\\`` device namespaces are not absolute here, so they
    reach ``_validate_path``, which refuses them.
    """

    @functools.wraps(original)
    def is_absolute_request(path: str) -> bool:
        if module.IS_WINDOWS:
            return is_qualified_path(path)
        result: bool = original(path)
        return result

    return is_absolute_request


def wrap_validate_path(original: Any, module: Any) -> Any:
    """Refuse a relative path that carries a Windows drive, share, device prefix or root.

    ``isabs`` is False for ``C:name`` and ``C:``, so upstream accepts them, and
    the helper scripts then resolve them against that drive's current
    directory, outside the workspace. Checked before and after normalization:
    ``a/../C:x`` normalizes to ``C:x``.

    :raises InvalidPath: For a path with a drive, UNC share, device prefix or root.
    """

    @functools.wraps(original)
    def _validate_path(relative_path: str) -> str:
        if not module.IS_WINDOWS:
            result: str = original(relative_path)
            return result
        if has_drive_or_root(relative_path):
            raise module.InvalidPath("Absolute paths are not allowed")
        validated: str = original(relative_path)
        if has_drive_or_root(validated):
            raise module.InvalidPath("Absolute paths are not allowed")
        return validated

    return _validate_path


def read_regular_file_beneath(root: Path, rel: str, max_bytes: int) -> bytes | None:
    """Read at most ``max_bytes + 1`` bytes of the regular file *root*/*rel* (Windows form).

    Same contract as upstream ``environment_filesystem.read_regular_file_beneath``:
    neither *root* nor any component below it may be a link, junction or other
    reparse point, and *rel* may not step outside *root*. Each name is looked up in
    its parent's handle, so a directory swapped after its check cannot redirect
    the read, and a name Windows would rewrite (a trailing dot or space) is refused.

    :param root: Absolute, resolved directory, e.g. a workspace root.
    :param rel: ``/``-separated path relative to *root*, e.g. ``"src/main.py"``.
    :param max_bytes: Read cap; one more byte is read so callers see overflow.
    :returns: The bytes read, or ``None`` when the path is unsafe, not a regular
        file or unreadable.
    """
    parts = rel.split("/")
    if not all(is_plain_name(part) for part in parts):
        return None
    try:
        with hold_directories(root, parts[:-1], follow_base=False) as parent:
            fd = open_beneath(parent, parts[-1], GENERIC_READ | FILE_READ_ATTRIBUTES)
    except OSError:
        return None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or is_reparse_stat(info):
            return None
        chunks: list[bytes] = []
        remaining = max_bytes + 1
        while remaining > 0 and (chunk := os.read(fd, remaining)):
            chunks.append(chunk)
            remaining -= len(chunk)
        return b"".join(chunks)
    except OSError:
        return None
    finally:
        os.close(fd)


def wrap_read_regular_file_beneath(original: Any, module: Any) -> Any:
    """Route ``read_regular_file_beneath`` to the held-handle form on Windows."""

    @functools.wraps(original)
    def wrapper(root: Path, rel: str, max_bytes: int) -> bytes | None:
        if module.IS_WINDOWS:
            return read_regular_file_beneath(root, rel, max_bytes)
        result: bytes | None = original(root, rel, max_bytes)
        return result

    return wrapper
