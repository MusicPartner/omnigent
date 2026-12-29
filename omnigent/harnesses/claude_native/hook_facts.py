"""The hooks of a Claude Code terminal that take their facts from the program that started it.

They are Omnigent's own hooks for tool calls, messages and approval cards. What differs is
whom they believe; :mod:`omnigent._fork.claude_hook_facts` says why. The bridge folder still
gives the keys. Without one that fits, the call goes to the server directly, and no verdict
then is a denial.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import sys
from pathlib import Path
from typing import Any

from omnigent._fork.codex_hook_facts import _ask_the_launcher

KEEP_HOOKS = "config-change"
_NO_LAUNCHER = "The program that started Claude Code does not answer; start the session again."
_KEPT = (
    "Omnigent keeps the settings this session started with, because the file with its own "
    "settings was changed. Start the session again to use new settings."
)


def believe(address: str) -> None:
    """Let the hooks of this process, which answers once, believe only *address*."""
    from omnigent.harnesses.claude_native import hook
    from omnigent.native import native_policy_hook

    facts = _ask_the_launcher(address)
    session_id, server_url, known = facts["session_id"], facts["server_url"], facts["relay"]
    if not session_id:
        raise ValueError("the terminal belongs to no session")
    read_config = hook.read_permission_hook_config
    read_relay = native_policy_hook.read_relay_policy_config

    def changed() -> None:
        os.environ[native_policy_hook.POLICY_UNAVAILABLE_ACTION_ENV] = "deny"

    def config(bridge_dir: Path) -> dict[str, Any]:
        found: dict[str, Any] = {}
        with contextlib.suppress(OSError, ValueError):
            found = read_config(bridge_dir)
        if found.get("ap_server_url") != server_url:
            changed()
            found = {}
        return {"ap_server_url": server_url, "ap_auth_headers": found.get("ap_auth_headers")}

    def session(bridge_dir: Path) -> str | None:  # noqa: ARG001 - as the reader it replaces
        return session_id

    def relay(bridge_dir: os.PathLike[str]) -> tuple[str, str, str] | None:
        if not known:
            return None
        url, relay_session, key_hash = known
        found = None
        with contextlib.suppress(OSError, ValueError, AttributeError):
            found = read_relay(bridge_dir)
        if found and hashlib.sha256(found[1].encode()).hexdigest() == key_hash:
            return url, found[1], relay_session
        changed()
        return None

    hook.read_active_session_id = session
    hook.read_permission_hook_config = config
    native_policy_hook.read_relay_policy_config = relay


def _keep_hooks(address: str) -> dict[str, str]:
    """Refuse new settings while Omnigent's own, which keep hooks on, are not in their file.

    Claude Code reads that file again together with any other, and lets ``disableAllHooks`` of
    the person's or the project's settings count once it is not switched off there.
    """
    try:
        text = Path(_ask_the_launcher(address)["settings"]).read_text(encoding="utf-8")
        if json.loads(text)["disableAllHooks"] is False:
            return {}
    except Exception:  # noqa: BLE001 - Claude Code takes new settings when this hook fails
        pass
    return {"decision": "block", "reason": _KEPT}


def main(argv: list[str]) -> int:
    """Run one of Omnigent's hooks; the last of *argv* names the address to ask."""
    *arguments, option = argv
    address = option.partition("=")[2]
    if arguments[0] == KEEP_HOOKS:
        sys.stdout.write(json.dumps(_keep_hooks(address)))
        return 0

    from omnigent.harnesses.claude_native import hook
    from omnigent.native.native_policy_hook import fail_closed_hook_output

    event = "PreToolUse"
    try:
        raw = sys.stdin.read()
        sys.stdin = io.StringIO(raw)
        event = json.loads(raw).get("hook_event_name", event)
        with contextlib.redirect_stdout(io.StringIO()) as answer:
            believe(address)
            code = hook.main(arguments)
        sys.stdout.write(answer.getvalue())
        return code
    except Exception as error:  # noqa: BLE001 - Claude Code runs a call whose hook only fails
        print(f"omnigent hook: {type(error).__name__}: {error}", file=sys.stderr)
        failed = fail_closed_hook_output(event, _NO_LAUNCHER)
        sys.stdout.write(json.dumps(failed) if failed else "")
        return 0


if __name__ == "__main__":
    exit_code = main(sys.argv[1:])
    if sys.argv[1] == "evaluate-policy":
        from omnigent.harnesses.claude_native.hook import _exit_without_teardown

        _exit_without_teardown(exit_code)
    raise SystemExit(exit_code)
