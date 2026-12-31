"""``/mcp`` shows what the servers of a Copilot CLI (ACP) are doing, and reconnects one of them.

The same two controls as the Copilot SDK's. The CLI reports the state of its servers in events of
its own, also between turns. A reconnect is its own ``/mcp disable`` and ``/mcp enable``, which
the CLI answers without a model and which count for this session only.
"""

# ruff: noqa: ARG001

from __future__ import annotations

import dataclasses
import functools
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping
from typing import TYPE_CHECKING, Any

from omnigent._fork.patches import Patch, register

if TYPE_CHECKING:
    import asyncio

    from omnigent.inner.executor import LiveMcpServerStatus

_EXECUTOR = "omnigent.inner.acp_executor"
_LOADED = "session.mcp_servers_loaded"
_CHANGED = "session.mcp_server_status_changed"
MCP_EVENTS = (_LOADED, _CHANGED)
# The words of the page's "Starting MCP servers".
_STARTUPS = {
    "pending": "starting",
    "connected": "ready",
    "failed": "failed",
    "needs-auth": "failed",
}
# As long as the Copilot SDK's.
_RECONNECT_TIMEOUT_S = 30.0
_BUSY = "GitHub Copilot is working on a turn. Try again once the session is idle."
_SWITCHED_OFF = "This server is switched off."
_LEFT_OFF = "The last reconnect stopped this server and could not start it again."


class LiveServers:
    """The servers of one CLI process, by its own names, as its events report them.

    :ivar turn: Held while a turn runs or a server is restarted: a second prompt would replace
        the running one.
    :ivar started: A server has started since the last turn ended.
    """

    def __init__(self) -> None:
        import asyncio

        self.turn = asyncio.Lock()
        self.started = False
        self._servers: dict[str, LiveMcpServerStatus] | None = None
        self._left_off: set[str] = set()

    def forget(self) -> None:
        self._servers = None
        self._left_off.clear()

    def _is_off(self, name: str) -> bool:
        server = (self._servers or {}).get(name)
        return server is not None and server.status == "disabled"

    def restart_ended(self, name: str) -> None:
        """Remember a server that the restart switched off and not on again."""
        if self._is_off(name):
            self._left_off.add(name)

    def switched_off(self, name: str) -> bool:
        """Whether a person switched the server off, and not a restart that failed."""
        return self._is_off(name) and name not in self._left_off

    def _starts(self) -> bool:
        return any(each.status == "pending" for each in (self._servers or {}).values())

    def startup_update(self) -> dict[str, Any]:
        """How far each server's start is, as an update that the turn's loop reads."""
        from omnigent._fork.copilot_session_report import MCP_STARTUP_UPDATE

        servers = {
            each.name: {"status": _STARTUPS[each.status], "error": each.error}
            for each in (self._servers or {}).values()
            if each.status in _STARTUPS
        }
        update = {"sessionUpdate": MCP_STARTUP_UPDATE, "servers": servers}
        return {"method": "session/update", "params": {"update": update}}

    def take(self, kind: object, data: Mapping[str, Any]) -> bool:
        """Note what one event says, and return whether it is about a start."""
        started = self._starts()
        self._note(kind, data)
        self._left_off = {name for name in self._left_off if self._is_off(name)}
        started = started or self._starts()
        self.started = self.started or started
        return started

    def _note(self, kind: object, data: Mapping[str, Any]) -> None:
        from omnigent.inner.executor import LiveMcpServerStatus

        if kind == _LOADED and isinstance(data.get("servers"), list):
            self._servers = {
                server["name"]: LiveMcpServerStatus(
                    # The page's key: Settings lists a plugin's server under its plugin.
                    name=f"plugin:{plugin}:{server['name']}"
                    if (plugin := server.get("pluginName"))
                    else server["name"],
                    status=str(server.get("status")),
                    error=server.get("error") or None,
                    scope=server.get("source") or None,
                )
                for server in data["servers"]
                if isinstance(server, dict) and isinstance(server.get("name"), str)
            }
        elif kind == _CHANGED and isinstance(name := data.get("serverName"), str):
            known = (self._servers or {}).get(name)
            self._servers = {
                **(self._servers or {}),
                name: LiveMcpServerStatus(
                    name=known.name if known else name,
                    status=str(data.get("status")),
                    error=data.get("error") or None,
                    scope=known.scope if known else data.get("configSource") or None,
                ),
            }

    def listed(self) -> list[LiveMcpServerStatus]:
        """The servers for the page, which says "Not loaded" for one that is left out.

        One that a restart left off is shown as failed, so that the page offers Reconnect.

        :raises TimeoutError: The CLI has not reported them.
        """
        if self._servers is None:
            raise TimeoutError("GitHub Copilot has not reported its MCP servers")
        return [
            dataclasses.replace(each, status="failed", error=_LEFT_OFF)
            if name in self._left_off
            else each
            for name, each in self._servers.items()
            if each.status != "not_configured"
        ]

    def find(self, shown_name: str) -> str:
        """The CLI's name of the server that the page calls *shown_name*."""
        from omnigent.inner.executor import LiveMcpServerUnknown

        for name, server in (self._servers or {}).items():
            if server.name == shown_name and server.status != "not_configured":
                return name
        raise LiveMcpServerUnknown(shown_name)

    def state(self, name: str) -> LiveMcpServerStatus:
        return (self._servers or {})[name]


async def _restart(executor: Any, module: Any, shown_name: str) -> None:
    import asyncio

    from omnigent._fork.copilot_assets import disabled_copilot_servers
    from omnigent.harnesses.claude_native.mcp_controls import (
        McpServerNameInvalid,
        validate_mcp_server_name,
    )
    from omnigent.inner.copilot_cli_modes import _command_reply
    from omnigent.inner.executor import LiveMcpReconnectRefused

    servers: LiveServers = executor._queue.servers
    name = servers.find(shown_name)
    # A restart would start a server that the person switched off, also since the start.
    if servers.switched_off(name) or name in await asyncio.to_thread(disabled_copilot_servers):
        raise LiveMcpReconnectRefused(_SWITCHED_OFF)
    try:
        validate_mcp_server_name(name)
    except McpServerNameInvalid as exc:
        raise LiveMcpReconnectRefused(str(exc)) from exc

    async def refusal(command: str, *wrong: str) -> str | None:
        said = await _command_reply(
            executor, module.AcpExecutor._rpc, executor._session_id, f"/mcp {command} {name}"
        )
        server = servers.state(name)
        if server.status not in wrong:
            return None
        return server.error or said.strip() or f"It is {server.status}."

    try:
        stays_on = await refusal("disable", "connected", "failed", "needs-auth", "pending")
    finally:
        # In any case: a command that failed can have switched the server off.
        try:
            stays_off = await refusal("enable", "disabled", "failed")
        finally:
            servers.restart_ended(name)
    if refused := stays_off or stays_on:
        raise LiveMcpReconnectRefused(refused)


def _supports(_original: None, module: Any) -> Callable[..., bool]:
    from omnigent.inner.copilot_cli_agent import drives_copilot_cli

    def supports_live_mcp_control(self: Any) -> bool:
        return drives_copilot_cli(self)

    return supports_live_mcp_control


def _runs(executor: Any) -> bool:
    process = executor._proc
    return process is not None and process.returncode is None and executor._session_id is not None


def _statuses(_original: None, _module: Any) -> Callable[..., Any]:
    async def live_mcp_statuses(self: Any, session_key: str) -> list[LiveMcpServerStatus] | None:
        return self._queue.servers.listed() if _runs(self) else None

    return live_mcp_statuses


def _reconnect(_original: None, module: Any) -> Callable[..., Any]:
    async def reconnect_live_mcp_server(self: Any, session_key: str, name: str) -> None:
        import asyncio

        from omnigent.inner.executor import LiveMcpHarnessNotRunning, LiveMcpReconnectRefused

        if not _runs(self):
            raise LiveMcpHarnessNotRunning(session_key)
        turn = self._queue.servers.turn
        if turn.locked():
            raise LiveMcpReconnectRefused(_BUSY)
        await turn.acquire()
        restart = asyncio.create_task(_restart(self, module, name))

        def ended(task: asyncio.Task[None]) -> None:
            turn.release()
            if not task.cancelled():
                task.exception()  # also when nobody waits for it any more

        # It goes on when nobody waits any more: cut off, it would leave the server off.
        restart.add_done_callback(ended)
        async with asyncio.timeout(_RECONNECT_TIMEOUT_S):
            await asyncio.shield(restart)

    return reconnect_live_mcp_server


def _run_turn(
    original: Callable[..., AsyncGenerator[Any, None]], _module: Any
) -> Callable[..., AsyncGenerator[Any, None]]:
    from omnigent.inner.copilot_cli_agent import drives_copilot_cli

    @functools.wraps(original)
    async def run_turn(self: Any, *args: Any, **kwargs: Any) -> AsyncGenerator[Any, None]:
        from omnigent.inner.executor import ExecutorError, TurnComplete

        turn = original(self, *args, **kwargs)
        servers = self._queue.servers if drives_copilot_cli(self) else LiveServers()
        async with servers.turn:
            try:
                async for event in turn:
                    if isinstance(event, (ExecutorError, TurnComplete)):
                        break
                    yield event
                else:
                    return
            finally:
                await turn.aclose()
                servers.started = False
        # After the lock: a reader stops at the last event, and a failed turn's error can keep
        # this generator open.
        yield event

    return run_turn


def _drain_stale_queue(
    original: Callable[..., Awaitable[None]], _module: Any
) -> Callable[..., Awaitable[None]]:
    from omnigent.inner.copilot_cli_agent import drives_copilot_cli

    @functools.wraps(original)
    async def drain(self: Any) -> None:
        await original(self)
        # The servers start with the session, before the prompt that has to wait for them.
        if drives_copilot_cli(self) and self._queue.servers.started:
            self._queue.put_nowait(self._queue.servers.startup_update())

    return drain


for _name, _factory, _reason in (
    ("supports_live_mcp_control", _supports, "`/mcp` asks a Copilot CLI for its servers"),
    ("live_mcp_statuses", _statuses, "`/mcp` shows the state of a Copilot CLI's servers"),
    ("reconnect_live_mcp_server", _reconnect, "`/mcp` reconnects a server of a Copilot CLI"),
):
    register(Patch(_EXECUTOR, f"AcpExecutor.{_name}", _factory, None, _reason, create=True))
register(
    Patch(
        _EXECUTOR,
        "AcpExecutor.run_turn",
        _run_turn,
        "fe78cd5a7807d006",
        "keep a turn and the restart of an MCP server apart",
        layer=2,
    )
)
register(
    Patch(
        _EXECUTOR,
        "AcpExecutor._drain_stale_queue",
        _drain_stale_queue,
        "9cced843d75f0a2a",
        "show the servers that a Copilot CLI still starts when the prompt goes out",
    )
)
