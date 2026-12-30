"""Native Copilot's hooks call the runner's relay directly, the same way on every platform."""

from __future__ import annotations

import functools
import json
import secrets
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any
from weakref import WeakValueDictionary

from omnigent._fork.patches import Patch, register, replaces_upstream

if TYPE_CHECKING:
    from omnigent._fork.copilot_native_hooks import CopilotHooks

# In memory: the agent can edit the relay's file in the bridge folder.
_sessions: WeakValueDictionary[Path, CopilotHooks] = WeakValueDictionary()


def hooks_of(bridge_dir: Path) -> CopilotHooks | None:
    """Return what answers the Copilot session of *bridge_dir*, while its relay runs."""
    hooks = _sessions.get(bridge_dir)
    return None if hooks is None or hooks.relay._closed.is_set() else hooks


@replaces_upstream
def _http_plugin(original: Callable[..., Path], module: Any) -> Any:
    @functools.wraps(original)
    def write_approval_plugin(bridge_dir: Path, **_options: str) -> Path:
        from omnigent._fork.copilot_native_hooks import (
            EVENTS,
            hook_headers,
            hook_url,
            move_aside,
        )

        session = hooks_of(bridge_dir)
        if session is None:
            raise RuntimeError("the relay that answers Copilot's hooks is not running")
        relay = session.relay
        module._ensure_secure_bridge_dir(bridge_dir)
        # An older release left its hook command here, with a login to the server.
        for name in (module._APPROVAL_HOOK_ENTRY, module._APPROVAL_HOOK_WRAPPER):
            (bridge_dir / name).unlink(missing_ok=True)
        plugin_dir: Path = bridge_dir / module._APPROVAL_PLUGIN_DIR
        # Another plugin of the same name would replace this one, so nobody may know it before.
        manifest = {"name": f"omnigent-{secrets.token_hex(16)}", "version": "1.0.0"}
        hooks = {
            event: [
                {
                    "type": "http",
                    "url": hook_url(relay, event),
                    "headers": hook_headers(relay),
                    "timeoutSec": module.APPROVAL_HOOK_TIMEOUT_S,
                }
            ]
            for event in EVENTS
        }
        files = {"plugin.json": manifest, "hooks.json": {"version": 1, "hooks": hooks}}
        session.write_plugin(
            {
                plugin_dir / name: (json.dumps(content, indent=2) + "\n").encode()
                for name, content in files.items()
            }
        )
        # Copilot also loads skills, agents and MCP servers that lie in a plugin's folder.
        for entry in plugin_dir.iterdir():
            if entry.name not in files:
                move_aside(entry, bridge_dir)
        return plugin_dir

    return write_approval_plugin


def _relay_with_hooks(original: Callable[..., Any], _module: Any) -> Any:
    @functools.wraps(original)
    def start_tool_relay(
        *,
        bridge_dir: Path,
        loop: Any,
        policy_client: Any = None,
        session_id: str | None = None,
        **options: Any,
    ) -> Any:
        from omnigent.harnesses.copilot_native.bridge import bridge_root

        relay = original(
            bridge_dir=bridge_dir,
            loop=loop,
            policy_client=policy_client,
            session_id=session_id,
            **options,
        )
        if bridge_dir.parent == bridge_root() and policy_client is not None and session_id:
            from omnigent._fork.copilot_native_hooks import serve_copilot_hooks

            _sessions[bridge_dir] = serve_copilot_hooks(relay, loop, policy_client, session_id)
        return relay

    return start_tool_relay


register(
    Patch(
        "omnigent.harnesses.copilot_native.bridge",
        "write_approval_plugin",
        _http_plugin,
        "4b9aeafad4155cf3",
        "send every tool call to the policies, without a process per call",
    )
)
register(
    Patch(
        "omnigent.harnesses.claude_native.bridge",
        "start_tool_relay",
        _relay_with_hooks,
        "ecbeb18dfc7a67e0",
        "the relay of a native Copilot session answers its hooks",
    )
)
