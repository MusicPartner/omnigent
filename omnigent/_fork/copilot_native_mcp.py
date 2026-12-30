"""``/mcp`` shows which servers Copilot's terminal has switched off, and switches them.

As for Claude Code's terminal: nothing outside the terminal tells whether a server is connected,
so the answer lists the servers that are off, from Copilot's saved choices, and a choice is made
with Copilot's own ``/mcp enable`` and ``/mcp disable``, typed into the terminal. Copilot saves
it for the person, in every folder.
"""

from __future__ import annotations

import functools
import logging
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from omnigent._fork.patches import Patch, register

if TYPE_CHECKING:
    from fastapi.responses import Response

    from omnigent.runner.claude_native_mcp_controls import ClaudeNativeMcpControls

_logger = logging.getLogger(__name__)

_HARNESS = "copilot-native"
# As long as Claude Code's.
_SAVED_WITHIN_S = 15.0
_LOOK_S = 0.25
_BUSY = (
    "GitHub Copilot is working on a turn, waiting for an answer, or has text in its input line. "
    "Try again once its terminal is idle."
)
_NO_RECONNECT = (
    "GitHub Copilot has no command that reconnects one server. "
    "Type /mcp reload in its terminal to restart them all."
)
_SWITCHED_OFF = "This server is switched off in Settings."


def _saved_off() -> frozenset[str] | None:
    """The servers that Copilot's saved choices switch off, ``None`` when they are unreadable."""
    from omnigent.harnesses.copilot_native import bridge
    from omnigent.inner.copilot_hook_switch import read_settings

    settings = read_settings(bridge.copilot_home() / "settings.json")
    if settings is None:
        return None
    names = settings.get("disabledMcpServers")
    return (
        frozenset(n for n in names if isinstance(n, str))
        if isinstance(names, list)
        else frozenset()
    )


def _plugin_servers() -> dict[str, set[str]] | None:
    """The page's names of Copilot's servers by its own names, ``None`` when it lists none now."""
    from omnigent._fork.copilot_inventory import (
        CopilotListingError,
        copilot_cli_executable,
        copilot_mcp_servers,
    )

    shown: dict[str, set[str]] = {}
    try:
        servers = copilot_mcp_servers(copilot_cli_executable() or "copilot")
    except (CopilotListingError, OSError):
        _logger.warning("could not list the plugins' MCP servers", exc_info=True)
        return None
    for server in servers:
        name, plugin = server.summary["name"], server.summary.get("plugin")
        shown.setdefault(name, set()).add(f"plugin:{plugin}:{name}" if plugin else name)
    return shown


def _own_name(shown_name: str) -> str:
    """Copilot's name for the server that the page calls *shown_name*."""
    is_plugins = shown_name.startswith("plugin:") and shown_name.count(":") > 1
    return shown_name.split(":", 2)[2] if is_plugins else shown_name


class _Controls:
    """Answers the live MCP routes for Copilot's terminal, and hands on every other session."""

    def __init__(self, claude: ClaudeNativeMcpControls) -> None:
        import asyncio

        self._claude = claude
        # One for all sessions, as the saved choices are.
        self._typing = asyncio.Lock()
        # Servers that this runner has shown as off or switched: the page's own list has no
        # project servers, so they would be gone once they are on.
        self._known: dict[str, set[str]] = {}
        self._plugins: dict[str, set[str]] = {}
        # The servers that were off at that listing; it starts a program, so not each time.
        self._listed_off: frozenset[str] = frozenset()

    def _is_copilot(self, session_id: str) -> bool:
        return self._claude._session_harness_name(session_id) == _HARNESS

    def handles(self, session_id: str) -> bool:
        return self._is_copilot(session_id) or self._claude.handles(session_id)

    async def status(self, session_id: str) -> Response:
        if not self._is_copilot(session_id):
            return await self._claude.status(session_id)
        return await self._answer(session_id)

    async def reconnect(self, session_id: str, name: str) -> Response:
        if not self._is_copilot(session_id):
            return await self._claude.reconnect(session_id, name)
        return await self._answer(session_id, reconnect_error=_NO_RECONNECT)

    async def set_enabled(self, session_id: str, name: str, *, enabled: bool) -> Response:
        if not self._is_copilot(session_id):
            return await self._claude.set_enabled(session_id, name, enabled=enabled)
        async with self._typing:
            refusal = await self._switch(session_id, name, "enable" if enabled else "disable")
        return refusal or await self._answer(session_id)

    async def _runs(self, session_id: str) -> bool:
        from omnigent.harness_aliases import native_terminal_name

        terminals = self._claude._resource_registry.terminal_registry
        name = native_terminal_name(_HARNESS)
        pane = terminals.get(session_id, name, "main") if terminals and name else None
        return pane is not None and await pane.is_alive()

    async def _answer(self, session_id: str, *, reconnect_error: str | None = None) -> Response:
        import asyncio

        from fastapi.responses import JSONResponse

        from omnigent.host.mcp_inventory import OMNIGENT_RELAY_SERVER
        from omnigent.live_mcp_limits import LiveMcpInventoryTooLarge
        from omnigent.runner.claude_native_mcp_controls import (
            _oversized_inventory_response,
            _snapshot_response,
        )

        if not await self._runs(session_id):
            self._known.pop(session_id, None)
            if reconnect_error:
                return JSONResponse({"error": "harness_not_running"}, status_code=409)
            return JSONResponse({"running": False, "servers": []})
        saved = await asyncio.to_thread(_saved_off)
        if saved is None:
            refused = {"reconnect_error": reconnect_error} if reconnect_error else {}
            return JSONResponse(
                {"running": True, "servers": [], "status_unavailable": True, **refused}
            )
        if not saved <= self._listed_off:
            plugins = await asyncio.to_thread(_plugin_servers)
            if plugins is not None:
                self._plugins, self._listed_off = plugins, saved
        off = frozenset(
            shown
            for name in saved
            if name.casefold() != OMNIGENT_RELAY_SERVER
            for shown in self._plugins.get(name, {name})
        )
        known = self._known.setdefault(session_id, set())
        try:
            response = _snapshot_response(off, known, reconnect_error=reconnect_error)
        except LiveMcpInventoryTooLarge:
            return _oversized_inventory_response()
        if saved <= self._listed_off:  # else a plugin's server may have its bare name here
            known.update(off)
        return response

    async def _switch(self, session_id: str, shown_name: str, action: str) -> Response | None:
        """Type the command and wait for the saved choice; return the answer of a failure."""
        import asyncio

        from fastapi.responses import JSONResponse

        from omnigent._fork.copilot_assets import disabled_copilot_servers
        from omnigent.harnesses.claude_native.mcp_controls import (
            McpServerNameInvalid,
            validate_mcp_server_name,
        )
        from omnigent.harnesses.copilot_native import bridge
        from omnigent.host.mcp_inventory import OMNIGENT_RELAY_SERVER
        from omnigent.inner._subprocess_lifecycle import to_thread_joined
        from omnigent.runner.app_support import _client_safe_error_detail

        def failed(status_code: int, error: str, detail: str | None = None) -> Response:
            body = {"error": error, **({"detail": detail} if detail else {})}
            return JSONResponse(body, status_code=status_code)

        if not await self._runs(session_id):
            return failed(409, "harness_not_running")
        name = _own_name(shown_name)
        try:
            validate_mcp_server_name(name)
        except McpServerNameInvalid as exc:
            return failed(400, "invalid_request", str(exc))
        if name.casefold() == OMNIGENT_RELAY_SERVER:
            return failed(404, "mcp_server_unknown")
        if action == "enable" and name in await asyncio.to_thread(disabled_copilot_servers):
            return failed(502, "mcp_enable_refused", _SWITCHED_OFF)

        async def is_saved() -> bool:
            saved = await asyncio.to_thread(_saved_off)
            return saved is not None and (name in saved) == (action == "disable")

        if not await is_saved():
            epoch = self._claude._resource_registry.session_activity_epoch(session_id)
            async with self._claude._admit_input(session_id) as admitted:
                if (
                    not admitted
                    or self._claude._is_busy(session_id, epoch)
                    or not await asyncio.to_thread(_is_idle, session_id)
                ):
                    return failed(409, "harness_busy", _BUSY)
                # ``opens_turn`` comes from the patch in ``copilot_native_pane``.
                inject: Any = bridge.inject_user_message
                try:
                    await to_thread_joined(
                        inject,
                        bridge.bridge_dir_for_session_id(session_id),
                        content=f"/mcp {action} {name}",
                        opens_turn=False,
                    )
                except (RuntimeError, OSError) as exc:
                    detail = _client_safe_error_detail(
                        exc, context=f"copilot-native /mcp {action}"
                    )
                    return failed(503, f"mcp_{action}_failed", detail)
            until = time.monotonic() + _SAVED_WITHIN_S
            while not await is_saved():
                if time.monotonic() >= until:
                    return failed(504, f"mcp_{action}_timeout")
                await asyncio.sleep(_LOOK_S)
        self._known.setdefault(session_id, set()).add(shown_name)
        return None


def _is_idle(session_id: str) -> bool:
    """Whether the terminal rests and its input line is empty: typing would replace a draft."""
    from omnigent._fork.copilot_native_clear import _can_leave
    from omnigent._fork.copilot_native_status import _sessions

    session = _sessions.get(session_id)
    return session is not None and _can_leave(session)


def _answer_for_copilot(original: Callable[..., None], _module: Any) -> Callable[..., None]:
    @functools.wraps(original)
    def register_live_mcp_routes(*args: Any, claude_native: Any = None, **kwargs: Any) -> None:
        controls = None if claude_native is None else _Controls(claude_native)
        original(*args, claude_native=controls, **kwargs)

    return register_live_mcp_routes


register(
    Patch(
        "omnigent.runner.app",
        "register_live_mcp_routes",
        _answer_for_copilot,
        "388aadb944a1d6fb",
        "`/mcp` shows and switches the servers of Copilot's terminal",
    )
)
