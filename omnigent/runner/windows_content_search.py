"""Windows transport and output rules for the supplied-environment content search."""

from __future__ import annotations

import functools
import sys
from typing import Any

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


_SCRIPT_EDITS = (
    ("import json\nimport subprocess\n", "import json\nimport os\nimport subprocess\n"),
    (
        '            path = decode(data["path"])\n',
        '            path = decode(data["path"])\n'
        '            if os.sep == "\\\\":\n'
        '                path = path.replace("\\\\", "/")\n',
    ),
    (
        '{"matches": matches, "truncated": truncated, "warning": warning}, ensure_ascii=False\n',
        '{"matches": matches, "truncated": truncated, "warning": warning},\n'
        '    ensure_ascii=(os.sep == "\\\\"),\n',
    ),
)


def search_script(original: str) -> str:
    """Return the ripgrep helper script with forward-slash paths and ASCII JSON on Windows."""
    script = original
    for old, new in _SCRIPT_EDITS:
        if script.count(old) != 1:
            raise RuntimeError("upstream changed the content-search script; update the edits")
        script = script.replace(old, new)
    return script


def wrap_search_content(original: Any, module: Any) -> Any:
    """Run the search by argv when the environment is the local caller process on Windows."""

    @functools.wraps(original)
    async def search_content(environment: Any, *args: Any, **kwargs: Any) -> Any:
        from omnigent.inner.os_env import CallerProcessOSEnvironment

        if module.IS_WINDOWS and isinstance(environment, CallerProcessOSEnvironment):
            environment = _LaunchEnvironment(environment)
        return await original(environment, *args, **kwargs)

    return search_content
