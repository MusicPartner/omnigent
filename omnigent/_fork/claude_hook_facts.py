"""The policy hooks of a Claude Code terminal ask who judges, whatever the bridge folder says.

Upstream's hooks read the session, the relay and the server from the bridge folder, and allow
a call when they find none. The agent's shell runs as the same person and can write there. For
a session with a server, as :mod:`omnigent._fork.codex_hook_facts` does it for Codex:

* The hooks ask the runner that started Claude Code. It knows the session, also after
  ``/clear``, the relay and the server from its own work. The address is part of the hook's
  command, which Claude Code keeps from its start. No answer refuses the call.
* The files only give the keys. With a missing or a foreign one the server is asked directly,
  and refuses, or the call is refused, when it does not take the hook's own sign-in.
* Claude Code reads its settings again when one of the person's or the project's files changes.
  ``disableAllHooks`` in one of them would then count if Omnigent's settings file no longer
  says otherwise. So a ``ConfigChange`` hook refuses new settings while that file is changed.

A new start gets a new address and writes the files again, so no session stays locked. A runner
that starts ends the terminals of the one before it.

On Linux and macOS a call now starts Python instead of curl, and no longer uses the short time
in which an earlier "allow" counts, because both are read from the folder.

The shell can still see the address, as other users of a Linux or macOS machine can, and with it
the session and the server, but no key. It can end a hook with exit code 0, change the settings
file at the moment it is checked, change the model that the policy is told, change program files,
or start another Claude Code.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import sys
import weakref
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from omnigent._fork import codex_hook_facts

if TYPE_CHECKING:
    from omnigent.inner.terminal import TerminalInstance

_MODULE = "omnigent.harnesses.claude_native.hook_facts"
_HOOKS = ("evaluate-policy", "permission-request", "elicitation")


@dataclass
class ClaudeTerminal(codex_hook_facts._Session):
    """What the hooks of one Claude Code may believe."""

    trace: Any = None
    # The settings file that Claude Code reads.
    settings: str = ""

    def facts(self) -> dict[str, Any]:
        """Return the facts of now, with a relay's key only as a hash."""
        self.session_id = self.trace.session_id or ""
        info = self.relay()
        relay = info and (
            info["url"],
            info["session_id"],
            hashlib.sha256(info["token"].encode()).hexdigest(),
        )
        return {
            "session_id": self.session_id,
            "server_url": self.server_url,
            "relay": relay,
            "settings": self.settings,
        }


def ask_the_launcher(bridge_dir: Path, instance: TerminalInstance) -> ClaudeTerminal | None:
    """Make the hooks in the session's settings file ask this process about *instance*."""
    from omnigent.harnesses.claude_native import bridge

    path = bridge_dir / bridge._INVOCATION_SETTINGS_FILE
    if not path.is_file():
        return None
    settings = json.loads(path.read_text(encoding="utf-8"))
    hooks = settings.get("hooks", {})
    # Registered together with the policy hooks, only for a session that has a server.
    if "PermissionRequest" not in hooks:
        return None
    server_url = bridge.read_permission_hook_config(bridge_dir)["ap_server_url"]
    terminal = ClaudeTerminal(
        bridge_dir, "", str(server_url), None, trace=instance.lifecycle_trace, settings=str(path)
    )
    secret = secrets.token_urlsafe(32)
    address = codex_hook_facts._answer_for(terminal, secret)
    weakref.finalize(instance, codex_hook_facts._sessions.pop, secret, None)

    entries = (e for groups in hooks.values() for group in groups for e in group["hooks"])
    for entry in entries:
        text = " ".join([entry["command"], *entry.get("args", ())])
        for name in _HOOKS:
            if f" {name} --bridge-dir " in text:
                entry.update(_command(name, bridge_dir, address))
        if ".skill_shell_hook " in text:
            entry["args"].append(f"{codex_hook_facts._FLAG}={address}")
    if settings.get("disableAllHooks") is False:
        keep = {"type": "command", **_command("config-change", bridge_dir, address)}
        hooks["ConfigChange"] = [{"hooks": [keep]}]
    bridge._write_json_file(path, settings)
    return terminal


def _command(name: str, bridge_dir: Path, address: str) -> dict[str, Any]:
    from omnigent.harnesses.claude_native import bridge

    option = f"{codex_hook_facts._FLAG}={address}"
    parts = [sys.executable, "-I", "-m", _MODULE, name, "--bridge-dir", str(bridge_dir), option]
    if os.name == "nt":
        return {"command": parts[0], "args": ["-X", "utf8", *parts[1:]]}
    return {"command": bridge._with_launch_path(bridge._python_hook_command(parts))}
