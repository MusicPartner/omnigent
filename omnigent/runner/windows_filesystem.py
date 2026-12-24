"""Windows probe transport, absolute-path rule and no-follow reads for environment files."""

from __future__ import annotations

import functools
import os
import re
import stat
import sys
from pathlib import Path
from typing import Any

from omnigent import _platform
from omnigent.runner.python_probe import ScriptCommand, windows_python_argv
from omnigent.windows_reparse import (
    FILE_READ_ATTRIBUTES,
    GENERIC_READ,
    hold_directories,
    is_plain_name,
    is_reparse_stat,
    open_beneath,
    resolved_stat,
)
from omnigent.windows_rooted_paths import is_qualified_path


def is_confined_link_directory(path: Path, root: Path) -> bool:
    """Classify a link in search results without using metadata outside the scope."""
    try:
        if not is_reparse_stat(resolved_stat(path, allow_link=True)):
            return False
        target = path.resolve(strict=True)
        return target.is_relative_to(root) and stat.S_ISDIR(resolved_stat(target).st_mode)
    except OSError:
        return False


# File calls outside a comment that follow a Windows junction. The rewrite replaces them all.
_PLAIN_CALL = re.compile(
    r"^[^#\n]*(?:\bos\.(?:walk|scandir|listdir|l?stat|open|path\.(?:isdir|isfile|getsize))|(?<![\w.])open)\(",
    re.MULTILINE,
)
# Counts the entries of a folder the caller resolved already; nothing in it is opened.
_ENTRY_COUNT = "print(len(os.listdir(p)))"


def _probe_argv(script: str) -> list[str]:
    if "os.listdir(d)" in script or "os.walk(walk_root)" in script or "s = os.stat(p)" in script:
        script = (
            "from pathlib import Path\nimport stat\nfrom omnigent import windows_reparse as wr\n"
            + script.replace("os.listdir(d)", "wr.resolved_listdir(Path(d))")
            .replace("os.walk(walk_root)", "wr.resolved_walk(walk_root)")
            .replace(
                "os.stat(os.path.join(dirpath, name))", "wr.resolved_stat(Path(dirpath) / name)"
            )
            .replace(
                "        results.append({'n': name, 'p': p, 's': None, 'm': None, 'd': is_dir})",
                "        from omnigent.runner.windows_filesystem import "
                "is_confined_link_directory\n"
                "        is_dir = is_dir or is_confined_link_directory(\n"
                "            Path(dirpath) / name, Path(root))\n"
                "        results.append({'n': name, 'p': p, 's': None, 'm': None, 'd': is_dir})",
            )
            .replace("os.stat(p)", "wr.resolved_stat(Path(p))")
            .replace(
                "ls = os.lstat(p)",
                "from omnigent._fork.confined_fs import listing_lstat\n"
                "            ls, junction = listing_lstat(Path(p))",
            )
            .replace("'t': 'f'", "'t': 'd' if junction else 'f'")
            .replace("os.path.isdir(p)", "stat.S_ISDIR(st.st_mode)")
            # Entry ids use '/', like the host reader; a native cursor is accepted too.
            .replace(
                "        start = prefix + os.sep",
                "        cursor = cursor.replace(os.sep, '/')\n        start = prefix + '/'",
            )
            .replace(
                "open(p, 'rb')", "os.fdopen(wr.open_resolved(Path(p), wr.GENERIC_READ), 'rb')"
            )
        )
    if _PLAIN_CALL.search(script.replace(_ENTRY_COUNT, "")):
        raise RuntimeError("A filesystem probe would follow junctions out of the workspace")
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
        if _platform.IS_WINDOWS:
            return await module._run_os_env_async(self._os_env.launch_command, _probe_argv(script))
        return await module._run_os_env_async(
            self._os_env.shell, module._python_script_command(script)
        )

    return _run_python_probe


def wrap_run_os_env_async(original: Any) -> Any:
    """Run a marked filesystem probe by argv on Windows instead of through the shell."""

    @functools.wraps(original)
    async def _run_os_env_async(method: Any, *args: Any, **kwargs: Any) -> Any:
        if _platform.IS_WINDOWS and args and isinstance(args[0], ScriptCommand):
            launch = getattr(getattr(method, "__self__", None), "launch_command", None)
            if launch is not None:
                return await original(launch, _probe_argv(args[0].script))
        return await original(method, *args, **kwargs)

    return _run_os_env_async


def wrap_is_absolute_request(original: Any) -> Any:
    """Treat a full Windows drive path (``C:\\x``) or UNC share path as absolute.

    Only those take the browse route. ``C:x``, ``C:``, ``/x``, ``\\x`` and the
    ``\\\\?\\`` and ``\\\\.\\`` device namespaces are not absolute here, so they
    reach ``_validate_path``, which refuses them with the host workspace rule
    (``omnigent.windows_path_fixes.wrap_workspace_relative_path``).
    """

    @functools.wraps(original)
    def is_absolute_request(path: str) -> bool:
        if _platform.IS_WINDOWS:
            return is_qualified_path(path)
        result: bool = original(path)
        return result

    return is_absolute_request


def confined_relative_target(fs: Any, module: Any, path: str) -> tuple[str, str]:
    """Resolve a relative request inside the environment root, as read does.

    Unless outward links are admitted, paths resolving outside the root at
    check time are refused. The probe opens the resolved path without following links.

    :param fs: The ``CallerProcessFilesystem``.
    :param module: ``omnigent.runner.environment_filesystem``.
    :param path: Client-supplied relative path; ``""`` for the root.
    :returns: ``(target, prefix)``; entries keep the requested path as prefix.
    :raises InvalidPath: On an absolute or traversing path, or one whose
        resolved location escapes the root.
    :raises PathUnreachable: When an admitted outward link's target is out of reach.
    """
    validated = module._validate_path(path) if path else ""
    resolved = fs._resolve(validated)
    try:
        target = str(resolved.relative_to(fs._root))
    except ValueError:
        target = str(resolved)
    return target, validated


def wrap_target(original: Any, module: Any) -> Any:
    """On Windows, list and search a relative path at its confined, resolved location."""

    @functools.wraps(original)
    def _target(self: Any, path: str) -> tuple[str, str]:
        if _platform.IS_WINDOWS and not self._absolute(path):
            return confined_relative_target(self, module, path)
        result: tuple[str, str] = original(self, path)
        return result

    return _target


def wrap_stat(original: Any, module: Any) -> Any:
    """On Windows, refuse relative paths that escape the root at check time."""

    @functools.wraps(original)
    async def stat(self: Any, path: str) -> Any:
        if _platform.IS_WINDOWS:
            target, prefix = confined_relative_target(self, module, path)
            if prefix and target != prefix:
                from dataclasses import replace

                entry = await original(self, target)
                return replace(entry, id=prefix, path=prefix, name=os.path.basename(prefix))
        return await original(self, path)

    return stat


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


def wrap_read_regular_file_beneath(original: Any) -> Any:
    """Route ``read_regular_file_beneath`` to the held-handle form on Windows."""

    @functools.wraps(original)
    def wrapper(root: Path, rel: str, max_bytes: int) -> bytes | None:
        if _platform.IS_WINDOWS:
            return read_regular_file_beneath(root, rel, max_bytes)
        result: bytes | None = original(root, rel, max_bytes)
        return result

    return wrapper
