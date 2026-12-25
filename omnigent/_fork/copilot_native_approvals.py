"""Copilot's own permission questions as web cards: on Windows too, and never left open."""

from __future__ import annotations

import functools
import json
import os
import shlex
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from omnigent._fork.patches import Patch, register

_ENTRY = (
    "import sys\n"
    "from pathlib import Path\n"
    "from omnigent._fork.copilot_native_approvals import main\n"
    "sys.exit(main(Path(__file__).parent))\n"
)
# At most a virtual environment's launcher, the shell and Copilot stand above the hook.
_CALLERS = 3
_CALLER_POLL_S = 1.0


def _powershell(entry: Path) -> str:
    """Return the PowerShell command that runs *entry* with this interpreter."""
    from omnigent.native.shell import shell_join

    return shell_join([sys.executable, "-I", "-X", "utf8", str(entry)], consumer="powershell")


def _plugin_for_every_host(original: Callable[..., Path], module: Any) -> Any:
    @functools.wraps(original)
    def write_approval_plugin(bridge_dir: Path, **options: str) -> Path:
        plugin_dir = original(bridge_dir, **options)
        entry = bridge_dir / module._APPROVAL_HOOK_ENTRY
        entry.write_text(_ENTRY, encoding="utf-8")
        if sys.platform == "win32":
            hooks_file = plugin_dir / "hooks.json"
            hooks = json.loads(hooks_file.read_text(encoding="utf-8"))
            (approval,) = hooks["hooks"]["permissionRequest"]
            # A hook that cannot start must leave the question to Copilot, not deny the call.
            approval["powershell"] = f"{_powershell(entry)}; exit 0"
            hooks_file.write_text(json.dumps(hooks, indent=2) + "\n", encoding="utf-8")
        return plugin_dir

    return write_approval_plugin


def _load_exports(wrapper: Path) -> None:
    """Take the server address and login from the private ``sh`` wrapper Windows cannot run."""
    for line in wrapper.read_text(encoding="utf-8").splitlines():
        if line.startswith("export "):
            name, _, value = shlex.split(line)[1].partition("=")
            os.environ[name] = value


def _end_with_callers() -> None:
    """End this hook once a caller is gone: the server closes the card of a dropped connection."""
    import psutil

    callers = psutil.Process().parents()[:_CALLERS]
    while all(caller.is_running() for caller in callers):
        time.sleep(_CALLER_POLL_S)
    os._exit(0)


def main(bridge_dir: Path) -> int:
    """Answer one ``permissionRequest`` for the session of *bridge_dir*."""
    threading.Thread(target=_end_with_callers, daemon=True).start()
    from omnigent.harnesses.copilot_native import bridge, hook

    if sys.platform == "win32":
        _load_exports(bridge_dir / bridge._APPROVAL_HOOK_WRAPPER)
    return hook.main()


register(
    Patch(
        "omnigent.harnesses.copilot_native.bridge",
        "write_approval_plugin",
        _plugin_for_every_host,
        "4b9aeafad4155cf3",
        "run the approval hook on Windows, and end it with the terminal so no card stays open",
    )
)
