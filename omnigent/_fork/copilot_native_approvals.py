"""Native Copilot's hook: tool calls go to the policies, its own questions become web cards."""

from __future__ import annotations

import functools
import io
import json
import os
import sys
import threading
import time
import types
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
_TOOL_EVENTS = ("preToolUse", "postToolUse", "postToolUseFailure")
# At most a virtual environment's launcher, the shell and Copilot stand above the hook.
_CALLERS = 3
_CALLER_POLL_S = 1.0


def _powershell(entry: Path) -> str:
    """Return the PowerShell command that runs *entry* with this interpreter.

    Without ``Stop`` a missing interpreter would end with exit code 0, and the call would run.
    """
    from omnigent.native.shell import shell_join

    command = shell_join([sys.executable, "-I", "-X", "utf8", str(entry)], consumer="powershell")
    return f"$ErrorActionPreference = 'Stop'; {command}; exit $LASTEXITCODE"


def _plugin_for_every_host(original: Callable[..., Path], module: Any) -> Any:
    @functools.wraps(original)
    def write_approval_plugin(bridge_dir: Path, **options: str) -> Path:
        plugin_dir = original(bridge_dir, **options)
        entry = bridge_dir / module._APPROVAL_HOOK_ENTRY
        entry.write_text(_ENTRY, encoding="utf-8")
        hooks_file = plugin_dir / "hooks.json"
        config = json.loads(hooks_file.read_text(encoding="utf-8"))
        (command,) = config["hooks"]["permissionRequest"]
        if sys.platform == "win32":
            command["powershell"] = _powershell(entry)
            # Windows cannot run the ``sh`` wrapper, and the hook does not need its login.
            (bridge_dir / module._APPROVAL_HOOK_WRAPPER).unlink()
        config["hooks"].update({event: [command] for event in _TOOL_EVENTS})
        hooks_file.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
        return plugin_dir

    return write_approval_plugin


def _relay_questions(original: Callable[..., type], _module: Any) -> Any:
    """Let the relay pass on permission questions: its login is renewed, a hook's is not."""

    @functools.wraps(original)
    def tool_relay_handler_factory(token: str, *args: Any, **options: Any) -> type:
        base: Any = original(token, *args, **options)
        routes = {
            f"/v1/sessions/{options.get('session_id')}{route}": route
            for route in ("/hooks/permission-request", "/hooks/native-permission-request")
        }

        class _QuestionRelayHandler(base):  # type: ignore[misc]
            def do_POST(self) -> None:
                if (route := routes.get(self.path)) is None:
                    super().do_POST()
                elif self.headers.get("Authorization") != f"Bearer {token}":
                    self.send_error(401)
                elif (payload := self._read_json_body()) is None:
                    self.send_error(400)
                else:
                    self._proxy_parked_request(payload, route, watch_disconnect=True)

        return _QuestionRelayHandler

    return tool_relay_handler_factory


def _end_with_callers() -> None:
    """End this hook once a caller is gone: the server closes the card of a dropped connection."""
    import psutil

    process = psutil.Process()
    callers: list[psutil.Process] = []
    # Not ``parents()``: it walks the whole chain, which takes 0.3 seconds on Windows.
    while len(callers) < _CALLERS and (process := process.parent()):
        callers.append(process)
    while all(caller.is_running() for caller in callers):
        time.sleep(_CALLER_POLL_S)
    os._exit(1)


def use_relay(bridge_dir: Path) -> tuple[str, str]:
    """Log this process in to the relay of *bridge_dir*; return its address and session."""
    from omnigent.native import native_policy_hook

    relay_url, token, session_id = native_policy_hook.read_relay_policy_config(bridge_dir) or (
        "",
        "",
        "",
    )
    os.environ[native_policy_hook._AUTH_HEADERS_ENV] = json.dumps(
        {"Authorization": f"Bearer {token}"}
    )
    return relay_url, session_id


def _ask_person(bridge_dir: Path, request: bytes) -> int:
    """Show one ``permissionRequest`` as a card, through the relay of *bridge_dir*."""
    from omnigent.harnesses.copilot_native import hook

    os.environ[hook._SERVER_URL_ENV], os.environ[hook._SESSION_ID_ENV] = use_relay(bridge_dir)
    sys.stdin = io.StringIO(request.decode("utf-8", errors="replace"))
    return hook.main()


def main(bridge_dir: Path) -> int:
    """Answer one hook event of the session of *bridge_dir*."""
    threading.Thread(target=_end_with_callers, daemon=True).start()
    if "httpx" not in sys.modules:
        # Copilot waits for the hook's imports, and httpx's command line needs many.
        sys.modules.setdefault("httpx._main", types.ModuleType("httpx._main"))
    request = sys.stdin.buffer.read()
    try:
        payload = json.loads(request)
    except (ValueError, RecursionError):
        payload = None
    if not isinstance(payload, dict):
        payload = {}
    if payload.get("hookName") == "permissionRequest":
        return _ask_person(bridge_dir, request)
    from omnigent._fork.copilot_native_policy import hook_answer

    answer = hook_answer(bridge_dir, payload)
    if answer is not None:
        sys.stdout.write(json.dumps(answer))
        sys.stdout.flush()
    return 0


register(
    Patch(
        "omnigent.harnesses.copilot_native.bridge",
        "write_approval_plugin",
        _plugin_for_every_host,
        "4b9aeafad4155cf3",
        "send every tool call to the policies, on Windows too, and leave no card open",
    )
)
register(
    Patch(
        "omnigent.harnesses.claude_native.bridge",
        "_tool_relay_handler_factory",
        _relay_questions,
        "87ce4fb250077ba3",
        "native Copilot's questions still reach the web after the launch login expired",
    )
)
