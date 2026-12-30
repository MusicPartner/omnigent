"""``/mcp`` reads and reconnects the servers of a running Copilot SDK session."""

from __future__ import annotations

import sys
from enum import Enum
from types import ModuleType, SimpleNamespace

import pytest

from omnigent._fork import patches
from omnigent.inner.copilot_executor import CopilotExecutor, _CopilotSessionState
from omnigent.inner.executor import (
    LiveMcpHarnessNotRunning,
    LiveMcpReconnectRefused,
    LiveMcpServerStatus,
    LiveMcpServerUnknown,
)

patches.install()


class _Status(Enum):
    CONNECTED = "connected"
    FAILED = "failed"
    DISABLED = "disabled"
    NOT_CONFIGURED = "not_configured"


class _Source(Enum):
    USER = "user"
    PLUGIN = "plugin"


class _RpcError(Exception):
    def __init__(self, message: str) -> None:
        self.message = message
        super().__init__(f"JSON-RPC Error -32000: {message}")


def _server(name: str, status: _Status, **fields: object) -> SimpleNamespace:
    return SimpleNamespace(
        **{"name": name, "status": status, "error": None, "source": _Source.USER, **fields}
    )


async def test_the_panel_reads_and_reconnects_the_servers_of_a_running_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    servers = [
        _server("docs", _Status.CONNECTED),
        _server(
            "search",
            _Status.FAILED,
            error="HTTP 401",
            source=_Source.PLUGIN,
            source_plugin="tools",
        ),
        _server("wiki", _Status.FAILED, source=None),
        _server("mail", _Status.DISABLED),
        _server("gone", _Status.NOT_CONFIGURED),
    ]
    restarted: list[str] = []

    async def listed() -> SimpleNamespace:
        return SimpleNamespace(servers=servers)

    async def restart(request: SimpleNamespace) -> None:
        restarted.append(request.server_name)
        if request.server_name == "wiki":
            raise _RpcError("still unauthorized")

    copilot = ModuleType("copilot")
    copilot.JsonRpcError = _RpcError  # type: ignore[attr-defined]
    rpc = ModuleType("copilot.rpc")
    rpc.MCPRestartServerRequest = SimpleNamespace  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "copilot", copilot)
    monkeypatch.setitem(sys.modules, "copilot.rpc", rpc)

    executor = CopilotExecutor()
    assert executor.supports_live_mcp_control()
    # No session yet: the page says that the state appears once the agent runs.
    assert await executor.live_mcp_statuses("chat") is None
    with pytest.raises(LiveMcpHarnessNotRunning):
        await executor.reconnect_live_mcp_server("chat", "docs")

    mcp = SimpleNamespace(list=listed, restart_server=restart)
    state = _CopilotSessionState(session=SimpleNamespace(rpc=SimpleNamespace(mcp=mcp)))  # type: ignore[arg-type]
    executor._session_states["chat"] = state
    assert await executor.live_mcp_statuses("chat") == [
        LiveMcpServerStatus("docs", "connected", scope="user"),
        # Settings lists a plugin's server under its plugin.
        LiveMcpServerStatus("plugin:tools:search", "failed", "HTTP 401", "plugin"),
        LiveMcpServerStatus("wiki", "failed"),
        LiveMcpServerStatus("mail", "disabled", scope="user"),
    ]

    await executor.reconnect_live_mcp_server("chat", "plugin:tools:search")
    with pytest.raises(LiveMcpReconnectRefused, match=r"^still unauthorized$"):
        await executor.reconnect_live_mcp_server("chat", "wiki")
    # A restart must not start a server that the person switched off.
    with pytest.raises(LiveMcpReconnectRefused, match="switched off"):
        await executor.reconnect_live_mcp_server("chat", "mail")
    # Switched off in Settings while the session runs, so Copilot still shows it as connected.
    monkeypatch.setattr("omnigent._fork.copilot_assets.disabled_copilot_servers", lambda: ["docs"])
    with pytest.raises(LiveMcpReconnectRefused, match="switched off"):
        await executor.reconnect_live_mcp_server("chat", "docs")
    for unknown in ("search", "gone"):
        with pytest.raises(LiveMcpServerUnknown):
            await executor.reconnect_live_mcp_server("chat", unknown)
    assert restarted == ["search", "wiki"]

    state.closed = True
    assert await executor.live_mcp_statuses("chat") is None
