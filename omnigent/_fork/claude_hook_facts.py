"""The policy hooks of a Claude Code terminal ask who judges, whatever the bridge folder says.

Upstream's hooks read the session, the relay and the server from the bridge folder, and allow
a call when they find none. The agent's shell runs as the same person and can write there. For
a session with a server, as :mod:`omnigent._fork.codex_hook_facts` does it for Codex:

* The hooks ask the runner that started Claude Code. It knows the session, also after
  ``/clear``, the relay and the server from its own work. The address is part of the hook's
  command, which Claude Code keeps from its start. No answer refuses the call.
* The files only give the keys. With a missing or a foreign one the server is asked directly,
  and refuses, or the call is refused, when it does not take the hook's own sign-in.
* On Linux and macOS curl posts a tool call or message to the runner, which lets its relay
  judge it. Python starts only without an answer. The short time in which an earlier "allow"
  counts is not used, because it is read from the folder.

A new start gets a new address and writes the files again, so no session stays locked. A runner
that starts ends the terminals of the one before it.

This covers the bridge folder and nothing else. The shell can still write a ``PreToolUse`` hook
with ``updatedInput`` into the project's or the person's Claude settings: Claude Code loads it in
the running session, and it changes a call after the policy allowed it. Where bash runs the hook
on Linux or macOS, ``BASH_ENV`` in the ``env`` of those settings can end it as allowed. The shell
can see the address, as other users of a Linux or macOS machine can, and with it the session and
the server, but no key. It can end a hook with exit code 0, change the model that the policy is
told, change program files, or start another Claude Code. Once the runner has ended, and until
the host ends the terminal, another user of a Linux or macOS machine can take its port and answer.
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import http.client
import json
import os
import secrets
import shlex
import sys
import weakref
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from omnigent._fork import codex_hook_facts

if TYPE_CHECKING:
    from email.message import Message
    from io import BufferedIOBase

    from omnigent.inner.terminal import TerminalInstance

_MODULE = "omnigent.harnesses.claude_native.hook_facts"
_HOOKS = ("evaluate-policy", "permission-request", "elicitation")
_STARTED = "X-Omnigent-Policy-Started-At"
# The header that curl shows. Other users can read the address in the process list, not this file.
_KEY_FILE = "launcher_key"
_JSON = "application/json"
_TOOL_EVENTS = ("PreToolUse", "PostToolUse", "PostToolUseFailure")


@dataclass
class ClaudeTerminal(codex_hook_facts._Session):
    """What the hooks of one Claude Code may believe."""

    trace: Any = None
    key: str = field(default_factory=lambda: secrets.token_urlsafe(32))

    def facts(self) -> dict[str, Any]:
        """Return the facts of now, with a relay's key only as a hash."""
        self.session_id = self.trace.session_id or ""
        info = self.relay()
        relay = info and (
            info["url"],
            info["session_id"],
            hashlib.sha256(info["token"].encode()).hexdigest(),
        )
        return {"session_id": self.session_id, "server_url": self.server_url, "relay": relay}

    def judge(self, headers: Message, body: BufferedIOBase) -> tuple[int, bytes]:
        """Let the relay judge one event; for any status but 200 the hook starts Python."""
        info = self.relay()
        shown = headers.get("Authorization", "").encode()
        known = hmac.compare_digest(shown, f"Bearer {self.key}".encode())
        if not known or not info or info["session_id"] != self.trace.session_id:
            return 409, b""
        event = _whole_event(headers, body)
        if event is None:
            return 409, b""
        sent = {"Authorization": f"Bearer {info['token']}", _STARTED: headers[_STARTED]}
        with contextlib.closing(http.client.HTTPConnection(urlsplit(info["url"]).netloc)) as relay:
            relay.request("POST", "/hook/claude/evaluate-policy", event, sent)
            answer = relay.getresponse()
            return answer.status, answer.read()


def _whole_event(headers: Message, body: BufferedIOBase) -> bytes | None:
    """Return the posted event, or ``None`` unless it is one that a policy can judge.

    The agent's shell can add headers to the key's file, and so cut the event or change how it
    is read. The relay has no objection to an event that it does not know.
    """
    length = headers.get("Content-Length", "")
    if (
        not (length.isascii() and length.isdigit())
        or headers.get_all("Content-Type") != [_JSON]
        or "Transfer-Encoding" in headers
        or "Content-Encoding" in headers
    ):
        return None
    event = body.read(int(length))
    try:
        payload = json.loads(event)
    except (ValueError, RecursionError):
        return None
    if len(event) != int(length) or not isinstance(payload, dict):
        return None
    if payload.get("hook_event_name") == "UserPromptSubmit":
        whole = isinstance(payload.get("prompt"), str)
    else:
        tool = payload.get("tool_name")
        whole = (
            payload.get("hook_event_name") in _TOOL_EVENTS
            and isinstance(tool, str)
            and tool.strip() != ""
            and isinstance(payload.get("tool_input"), dict)
        )
    return event if whole else None


def ask_the_launcher(bridge_dir: Path, instance: TerminalInstance) -> None:
    """Make the hooks in the session's settings file ask this process about *instance*."""
    from omnigent.harnesses.claude_native import bridge

    path = bridge_dir / bridge._INVOCATION_SETTINGS_FILE
    if not path.is_file():
        return
    settings = json.loads(path.read_text(encoding="utf-8"))
    hooks = settings.get("hooks", {})
    # Registered together with the policy hooks, only for a session that has a server.
    if "PermissionRequest" not in hooks:
        return
    server_url = bridge.read_permission_hook_config(bridge_dir)["ap_server_url"]
    trace = instance.lifecycle_trace
    terminal = ClaudeTerminal(bridge_dir, "", str(server_url), None, trace=trace)
    if os.name != "nt":
        key = f"Authorization: Bearer {terminal.key}\n"
        bridge._write_private_file(bridge_dir / _KEY_FILE, key)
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
    bridge._write_json_file(path, settings)


def _command(name: str, bridge_dir: Path, address: str) -> dict[str, Any]:
    from omnigent.harnesses.claude_native import bridge

    option = f"{codex_hook_facts._FLAG}={address}"
    parts = [sys.executable, "-I", "-m", _MODULE, name, "--bridge-dir", str(bridge_dir)]
    if os.name == "nt":
        return {"command": parts[0], "args": ["-X", "utf8", *parts[1:], option]}
    command = bridge._python_hook_command(parts)
    if name != "evaluate-policy":
        return {"command": bridge._with_launch_path(f"{command} {option}")}
    from omnigent.native.native_policy_hook import POLICY_HOOK_DEADLINE_MARGIN_S

    seconds = int(bridge._CLAUDE_POLICY_HOOK_TIMEOUT_S - POLICY_HOOK_DEADLINE_MARGIN_S)
    # As upstream's, but it reads no address from the folder. The first of two equal headers
    # counts, so the key's file cannot name another time.
    curl = (
        f"curl -q -sf --noproxy '*' --connect-timeout 2 --max-time {seconds} -H 'Expect:' "
        f"-H 'Content-Type: {_JSON}' "
        f'-H "{_STARTED}: $started" -H @{shlex.quote(str(bridge_dir / _KEY_FILE))} '
        f"--data-binary @- {address}"
    )
    script = (
        f"started=$(date +%s); p=$(cat); out=$(printf '%s' \"$p\" | {curl}) && "
        "{ printf '%s' \"$out\"; exit 0; }; "
        f'printf \'%s\' "$p" | {command} --hook-started-at "$started" {option}'
    )
    return {"command": bridge._with_launch_path(script)}
