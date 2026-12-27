"""The policy hook of Claude Code and Codex in the terminal spares only Omnigent's own tools.

Upstream spares every name under Omnigent's prefix, because Omnigent's relay judges its own
tools. A server named ``omnigent__<name>``, which a project's files can bring, gets such names
too. The relay knows the session's tools and keeps their names in memory, since the agent's
shell can write its file. So the relay decides: a hook process asks it about every name under
the prefix, and without a relay the call goes to the policies.

Codex does not tell its hook which server a tool belongs to. ``omnigent_server_names`` leaves a
server out whose tools could have exactly the full name of one of Omnigent's; where one is
still in reach, the relay has such a name judged.
"""

from __future__ import annotations

import functools
import re
import sys
from collections.abc import Callable, Iterable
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


def claude_spelling(tool: str) -> str:
    """Return *tool* as Claude Code writes it: one ``_`` per UTF-16 unit it does not accept."""
    return re.sub(r"[^\w-]", lambda found: "__" if found[0] > "\uffff" else "_", tool, flags=re.A)


def _is_own(payload: dict[str, Any], tools: Iterable[str]) -> bool:
    from omnigent.harnesses.claude_native import bridge

    server = payload.get("mcp_server")
    # Claude Code names the server and where it was configured: on its command line, by
    # Omnigent, or in the company's managed file, which may start the relay.
    if isinstance(server, dict) and (
        server.get("name") != "omnigent"
        or not (
            server.get("source") == "dynamic"
            or (server.get("source") == "enterprise" and bridge.managed_mcp_relay_configured())
        )
    ):
        return False
    name = payload["tool_name"].removeprefix(_PREFIX)
    return any(
        # Codex joins the server and the tool with exactly two "_".
        name in (claude_spelling(tool), re.sub(r"\W", "_", tool, flags=re.A).lstrip("_"))
        for tool in tools
    )


def _judged(payload: dict[str, Any], tools: Iterable[str]) -> dict[str, Any]:
    """Return *payload* so that upstream spares its call only for one of Omnigent's *tools*."""
    name = payload.get("tool_name")
    if not isinstance(name, str) or not name.startswith(_PREFIX) or _is_own(payload, tools):
        return payload
    return {**payload, "tool_name": ForeignTool(name)}


def _in_hook_process(original: Callable[..., Any], _module: Any) -> Callable[..., Any]:
    @functools.wraps(original)
    def request(hook_event: str, payload: dict[str, Any]) -> Any:
        spec = getattr(sys.modules["__main__"], "__spec__", None)
        if not spec or not spec.name.startswith(_HOOKS):
            return original(hook_event, payload)
        asked = original(hook_event, _judged(payload, ()))
        if asked and "mcp_server" in payload:
            asked["event"]["context"]["mcp_server"] = payload["mcp_server"]
        return asked

    return request


def _spared(relay: Any, request: dict[str, Any]) -> bool:
    """Whether a hook process asks about one of the tools that *relay* judges itself."""
    from omnigent._fork.omnigent_server_names import codex_server_could_offer

    event = request.get("event")
    context = event.get("context") if isinstance(event, dict) else None
    if not isinstance(event, dict) or not isinstance(context, dict):
        return False
    harness = context.get("harness")
    if harness not in ("claude-native", "codex-native"):
        return False
    call = event.get("request_data") or event.get("data")
    name = call.get("name") if isinstance(call, dict) else None
    return (
        isinstance(name, str)
        and name.startswith(_PREFIX)
        and _is_own({**context, "tool_name": name}, relay._advertised_tool_names)
        and not (harness == "codex-native" and codex_server_could_offer(name, relay._bridge_dir))
    )


def _in_relay(original: Callable[..., Any], _module: Any) -> Callable[..., Any]:
    @functools.wraps(original)
    def start_tool_relay(**options: Any) -> Any:
        relay = original(**options)
        httpd = relay._httpd

        class _Handler(httpd.RequestHandlerClass):  # type: ignore[misc]
            # Where there is curl, Claude Code's hook is no process of ours.
            def _handle_hook_evaluate(self, payload: dict[str, Any]) -> None:
                super()._handle_hook_evaluate(_judged(payload, relay._advertised_tool_names))

            def _handle_policy_evaluate(self, payload: dict[str, Any]) -> None:
                if _spared(relay, payload):
                    self._send_json({"result": "POLICY_ACTION_ALLOW"})
                else:
                    super()._handle_policy_evaluate(payload)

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
