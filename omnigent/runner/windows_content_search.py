"""Windows transport and output rules for the supplied-environment content search."""

from __future__ import annotations

import contextlib
import functools
import os
import stat
import subprocess
import sys
import tempfile
import textwrap
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from omnigent import _platform
from omnigent.runner.python_probe import ScriptCommand, windows_python_argv


class _LaunchEnvironment:
    """Environment view that runs a marked script by argv instead of a shell."""

    def __init__(self, environment: Any) -> None:
        self._environment = environment

    def __getattr__(self, name: str) -> Any:
        return getattr(self._environment, name)

    async def shell(self, command: str, **kwargs: Any) -> Any:
        if not isinstance(command, ScriptCommand):
            return await self._environment.shell(command, **kwargs)
        argv = windows_python_argv(sys.executable, command.script)
        argv[1:1] = ["-I", "-X", "utf8"]
        return await self._environment.launch_command(argv, **kwargs)


# Resolves rg from absolute PATH entries only, so a workspace-planted rg.exe never runs.
_RG_COMMAND = """def rg_command():
    os.environ["NoDefaultCurrentDirectoryInExePath"] = "1"
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        candidate = os.path.join(entry, "rg.exe")
        if os.path.isabs(entry) and os.path.isfile(candidate):
            return candidate
    return "rg"
"""

_SCRIPT_EDITS = (
    ("import json\nimport subprocess\n", "import json\nimport os\nimport subprocess\n", 1),
    (
        '            path = decode(data["path"])\n',
        '            path = decode(data["path"])\n'
        '            if os.sep == "\\\\":\n'
        '                path = path.replace("\\\\", "/")\n',
        1,
    ),
    ("ensure_ascii=False", 'ensure_ascii=(os.sep == "\\\\")', 2),
    (
        'import threading\n\nargs = ["rg",',
        "import threading\n\n" + _RG_COMMAND + "\nargs = [rg_command(),",
        1,
    ),
)


def pinned_batches(command: str, options: list[str], paths: list[str]) -> Iterator[list[str]]:
    """Let rg select candidates, then pin each file and its parents during search."""
    from omnigent.windows_reparse import (
        GENERIC_READ,
        hold_directories,
        is_reparse_stat,
        open_beneath,
        resolved_stat,
    )

    starts = []
    for path in paths:
        try:
            resolved_stat(Path(path))
        except OSError:
            continue
        starts.append(path)
    if not starts:
        return
    args = [command, "--files", "--no-config", "--hidden", *options, "--", *starts]
    with (
        tempfile.TemporaryFile() as errors,
        subprocess.Popen(
            args, stdout=subprocess.PIPE, stdin=subprocess.DEVNULL, stderr=errors
        ) as listing,
        contextlib.ExitStack() as held,
    ):
        assert listing.stdout is not None
        batch: list[str] = []
        length = 0
        try:
            for line in listing.stdout:
                name = line.rstrip(b"\r\n").decode("utf-8")
                path = Path(name)
                if path.anchor or ".." in path.parts:
                    continue
                if batch and (len(batch) >= 64 or length + len(name) > 12000):
                    yield batch
                    held.close()
                    batch = []
                    length = 0
                with contextlib.ExitStack() as entry:
                    try:
                        parent = entry.enter_context(
                            hold_directories(Path.cwd(), path.parts[:-1], follow_base=False)
                        )
                        fd = open_beneath(parent, path.name, GENERIC_READ, share=1)
                        entry.callback(os.close, fd)
                        info = os.fstat(fd)
                    except OSError:
                        continue
                    if not stat.S_ISREG(info.st_mode) or is_reparse_stat(info):
                        continue
                    # Explicit rg paths bypass the directory walk's binary filter.
                    try:
                        prefix = os.read(fd, 8192)
                    except OSError:
                        continue
                    if b"\0" in prefix and not prefix.startswith((b"\xff\xfe", b"\xfe\xff")):
                        continue
                    held.enter_context(entry.pop_all())
                    batch.append(name)
                    length += len(name)
            if listing.wait() == 2:
                errors.seek(0)
                raise RuntimeError(errors.read(4096).decode("utf-8", "replace").strip())
            if batch:
                yield batch
        finally:
            if listing.poll() is None:
                listing.kill()


def search_script(original: str) -> str:
    """Return the ripgrep helper script with forward-slash paths and ASCII JSON on Windows."""
    script = original
    for old, new, count in _SCRIPT_EDITS:
        if script.count(old) != count:
            raise RuntimeError("upstream changed the content-search script; update the edits")
        script = script.replace(old, new)
    if os.name != "nt":
        return script
    start = script.index("with tempfile.TemporaryFile() as errors:")
    end = script.rindex('print(json.dumps({"truncated":')
    batches = """from omnigent.runner.windows_content_search import pinned_batches
import time
deadline = time.monotonic() + time_limit
options = [*glob_args, "--glob=!.git", *extra_args]
base = args[:-len(search_paths)]
try:
    for batch in pinned_batches(args[0], options, search_paths):
        time_limit = deadline - time.monotonic()
        if time_limit <= 0:
            truncated = True
            break
        args = base + batch
"""
    body = textwrap.indent(script[start:end], "        ")
    finish = """        if truncated:
            break
except FileNotFoundError:
    print(json.dumps({"error": "Install ripgrep (rg) on the runner host to search contents."}))
    raise SystemExit
except RuntimeError as exc:
    print(json.dumps({"error": str(exc) or "ripgrep could not list search candidates."}))
    raise SystemExit
"""
    return script[:start] + batches + body + finish + script[end:]


def wrap_search_content(original: Any) -> Any:
    """Run the search by argv when the environment is the local caller process on Windows."""

    @functools.wraps(original)
    async def search_content(environment: Any, *args: Any, **kwargs: Any) -> Any:
        from omnigent.inner.os_env import CallerProcessOSEnvironment

        if _platform.IS_WINDOWS and isinstance(environment, CallerProcessOSEnvironment):
            environment = _LaunchEnvironment(environment)
        return await original(environment, *args, **kwargs)

    return search_content
