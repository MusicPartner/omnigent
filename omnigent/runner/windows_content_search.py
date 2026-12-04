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


def search_script(original: str) -> str:
    """Return the ripgrep helper script with forward-slash paths and ASCII JSON on Windows."""
    script = original
    for old, new, count in _SCRIPT_EDITS:
        if script.count(old) != count:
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
