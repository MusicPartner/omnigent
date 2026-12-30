"""``/mcp`` shows what the Copilot SDK's servers are doing, and reconnects one of them.

The same two controls as the Claude SDK's: read the connections, and restart one by name.
"""

# ruff: noqa: ARG001

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from omnigent._fork.patches import Patch, register

if TYPE_CHECKING:
    from omnigent.inner.executor import LiveMcpServerStatus

_EXECUTOR = "omnigent.inner.copilot_executor"
# As long as Claude's.
_STATUS_TIMEOUT_S = 10.0
_RECONNECT_TIMEOUT_S = 30.0


def _shown_name(server: Any) -> str:
    """The page's key for *server*: Settings lists a plugin's server under its plugin."""
    plugin = getattr(server, "source_plugin", None)
    return f"plugin:{plugin}:{server.name}" if plugin else server.name


async def _servers(session: Any) -> list[tuple[Any, LiveMcpServerStatus]]:
    import asyncio

    from omnigent.inner.executor import LiveMcpServerStatus

    async with asyncio.timeout(_STATUS_TIMEOUT_S):
        listed = (await session.rpc.mcp.list()).servers
    return [
        (
            server,
            LiveMcpServerStatus(
                name=_shown_name(server),
                status=server.status.value,
                error=server.error or None,
                scope=server.source.value if server.source else None,
            ),
        )
        for server in listed
        # The page says "Not loaded" for a server that the answer leaves out.
        if server.status.value != "not_configured"
    ]


def _session(executor: Any, session_key: str) -> Any:
    state = executor._session_states.get(session_key)
    return None if state is None or state.closed else state.session


def _supports(_original: None, _module: Any) -> Callable[..., bool]:
    def supports_live_mcp_control(self: Any) -> bool:
        return True

    return supports_live_mcp_control


def _statuses(_original: None, _module: Any) -> Callable[..., Any]:
    async def live_mcp_statuses(self: Any, session_key: str) -> list[LiveMcpServerStatus] | None:
        session = _session(self, session_key)
        if session is None:
            return None
        return [status for _, status in await _servers(session)]

    return live_mcp_statuses


def _reconnect(_original: None, _module: Any) -> Callable[..., Any]:
    async def reconnect_live_mcp_server(self: Any, session_key: str, name: str) -> None:
        import asyncio

        from omnigent._fork.copilot_assets import disabled_copilot_servers
        from omnigent.inner.executor import (
            LiveMcpHarnessNotRunning,
            LiveMcpReconnectRefused,
            LiveMcpServerUnknown,
        )

        session = _session(self, session_key)
        if session is None:
            raise LiveMcpHarnessNotRunning(session_key)
        found = next((pair for pair in await _servers(session) if pair[1].name == name), None)
        if found is None:
            raise LiveMcpServerUnknown(name)
        server, status = found
        # A restart would start a server that the person switched off, also since the start.
        if status.status == "disabled" or server.name in await asyncio.to_thread(
            disabled_copilot_servers
        ):
            raise LiveMcpReconnectRefused("This server is switched off.")

        from copilot import JsonRpcError
        from copilot.rpc import MCPRestartServerRequest

        try:
            async with asyncio.timeout(_RECONNECT_TIMEOUT_S):
                await session.rpc.mcp.restart_server(
                    MCPRestartServerRequest(server_name=server.name)
                )
        except JsonRpcError as exc:
            raise LiveMcpReconnectRefused(exc.message) from exc

    return reconnect_live_mcp_server


for _name, _factory, _reason in (
    ("supports_live_mcp_control", _supports, "`/mcp` asks the Copilot SDK for its servers"),
    ("live_mcp_statuses", _statuses, "`/mcp` shows the state of the Copilot SDK's servers"),
    ("reconnect_live_mcp_server", _reconnect, "`/mcp` reconnects a server of the Copilot SDK"),
):
    register(Patch(_EXECUTOR, f"CopilotExecutor.{_name}", _factory, None, _reason, create=True))
