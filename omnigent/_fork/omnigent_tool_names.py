"""The policy hook of Claude Code and Codex in the terminal spares only Omnigent's own tools.

Upstream spares every name under Omnigent's prefix, because Omnigent's relay judges its own
tools. A server named ``omnigent__<name>``, which a project's files can bring, gets such names
too. The relay's file in the bridge folder lists the tools Omnigent offers in this session;
without it every call goes to the policies.

Codex does not tell its hook which server a tool belongs to, so there another server could still
give a tool exactly the full name of one of Omnigent's; ``omnigent_server_names`` leaves such a
server out of the session.
"""

from __future__ import annotations

import functools
import json
import re
import sys
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from omnigent._fork.patches import Patch, register

_PREFIX = "mcp__omnigent__"
# The hook of another terminal program keeps upstream's rule.
_HOOKS = ("omnigent.harnesses.claude_native.hook", "omnigent.harnesses.codex_native.hook")


class ForeignTool(str):
    """The name of a tool under Omnigent's prefix that is not Omnigent's."""

    def startswith(self, *_args: object) -> bool:
        """Fail upstream's prefix test, the only one made on the name before the policies."""
        return False


def _is_own(payload: dict[str, Any], tools: Iterable[str]) -> bool:
    server = payload.get("mcp_server")
    # Claude Code names the server and where it was configured: on its command line, by
    # Omnigent, or in the company's managed file.
    if isinstance(server, dict) and (
        server.get("name") != "omnigent" or server.get("source") not in ("dynamic", "enterprise")
    ):
        return False
    name = payload["tool_name"].removeprefix(_PREFIX)
    return any(
        # Claude Code's spelling of a tool name, then Codex's.
        name in (re.sub(r"[^\w-]", "_", tool, flags=re.A), re.sub(r"\W", "_", tool, flags=re.A))
        for tool in tools
    )


def _judged(payload: dict[str, Any], tools: Callable[[], Iterable[str]]) -> dict[str, Any]:
    """Return *payload* so that upstream spares its call only for one of Omnigent's *tools*."""
    name = payload.get("tool_name")
    if not isinstance(name, str) or not name.startswith(_PREFIX) or _is_own(payload, tools()):
        return payload
    return {**payload, "tool_name": ForeignTool(name)}


def _offered(bridge_dir: Path) -> Iterable[str]:
    from omnigent.harnesses.claude_native.bridge import _TOOL_RELAY_FILE, _relay_info_tool_names

    try:
        relay = json.loads((bridge_dir / _TOOL_RELAY_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ()
    return _relay_info_tool_names(relay) if isinstance(relay, dict) else ()


def _in_hook_process(original: Callable[..., Any], _module: Any) -> Callable[..., Any]:
    @functools.wraps(original)
    def request(hook_event: str, payload: dict[str, Any]) -> Any:
        spec = getattr(sys.modules["__main__"], "__spec__", None)
        if spec and spec.name.startswith(_HOOKS) and "--bridge-dir" in sys.argv[:-1]:
            bridge_dir = Path(sys.argv[sys.argv.index("--bridge-dir") + 1])
            payload = _judged(payload, lambda: _offered(bridge_dir))
        return original(hook_event, payload)

    return request


def _in_relay(original: Callable[..., Any], _module: Any) -> Callable[..., Any]:
    """Where there is curl, Claude Code's hook asks the relay, which has the list in memory."""

    @functools.wraps(original)
    def start_tool_relay(**options: Any) -> Any:
        relay = original(**options)
        httpd = relay._httpd

        class _Handler(httpd.RequestHandlerClass):  # type: ignore[misc]
            def _handle_hook_evaluate(self, payload: dict[str, Any]) -> None:
                super()._handle_hook_evaluate(
                    _judged(payload, lambda: relay._advertised_tool_names)
                )

        httpd.RequestHandlerClass = _Handler
        return relay

    return start_tool_relay


register(
    Patch(
        "omnigent.native.native_policy_hook",
        "hook_payload_to_evaluation_request",
        _in_hook_process,
        "7be3b408b01a1707",
        "judge another server's tools that carry Omnigent's name prefix",
        layer=1,
    )
)
register(
    Patch(
        "omnigent.harnesses.claude_native.bridge",
        "start_tool_relay",
        _in_relay,
        "ecbeb18dfc7a67e0",
        "judge another server's tools that carry Omnigent's name prefix",
        layer=1,
    )
)
