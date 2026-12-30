"""No reader sees the password or key of an address that an MCP server's error quotes."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from omnigent._fork import patches
from omnigent._fork.copilot_acp_live_mcp import _CHANGED, _LOADED, LiveServers
from omnigent._fork.copilot_live_mcp import _servers
from omnigent._fork.copilot_session_report import MCP_STARTUP_UPDATE, post_session_report
from omnigent.inner.claude_sdk_executor import _live_mcp_statuses
from omnigent.inner.executor import LiveMcpReconnectRefused
from omnigent.runtime.harnesses._executor_adapter import ExecutorAdapter
from tests.runtime.harnesses.test_executor_adapter import _live_mcp_client, _LiveMcpExecutor

patches.install()

_SAID = "HTTP 401 from https://ada:pa55@mcp.example.com/v1?api_key=k3y: refused"
_SHOWN = "HTTP 401 from https://mcp.example.com/v1 refused"


async def _claude_sdk() -> list[Any]:
    server = {"name": "docs", "status": "failed", "error": _SAID}
    return _live_mcp_statuses({"mcpServers": [server]})


async def _copilot_sdk() -> list[Any]:
    async def listed() -> SimpleNamespace:
        status = SimpleNamespace(value="failed")
        server = SimpleNamespace(name="docs", status=status, error=_SAID, source=None)
        return SimpleNamespace(servers=[server])

    session = SimpleNamespace(rpc=SimpleNamespace(mcp=SimpleNamespace(list=listed)))
    return [status for _, status in await _servers(session)]


def _acp_servers(kind: str) -> LiveServers:
    failed = {"status": "failed", "error": _SAID}
    servers = LiveServers()
    if kind == _LOADED:
        servers.take(_LOADED, {"servers": [{"name": "docs", **failed}]})
    else:
        servers.take(_CHANGED, {"serverName": "docs", **failed})
    return servers


async def _acp_loaded() -> list[Any]:
    return _acp_servers(_LOADED).listed()


async def _acp_changed() -> list[Any]:
    return _acp_servers(_CHANGED).listed()


@pytest.mark.parametrize("report", [_claude_sdk, _copilot_sdk, _acp_loaded, _acp_changed])
async def test_the_panel_shows_an_address_without_its_secrets(
    report: Callable[[], Awaitable[list[Any]]],
) -> None:
    # As long as the secret, so that the cut of a long reason falls into the address.
    refusal = LiveMcpReconnectRefused("x" * 270 + f" {_SAID}")
    adapter = ExecutorAdapter(
        executor_factory=lambda: _LiveMcpExecutor(refusal), session_key="conv_live_mcp"
    )
    adapter._ensure_executor().statuses = await report()
    async with _live_mcp_client(adapter) as client:
        shown = (await client.get("/v1/sessions/conv_live_mcp/mcp-status")).json()
        refused = await client.post(
            "/v1/sessions/conv_live_mcp/mcp-reconnect", json={"name": "docs"}
        )
    assert [server["error"] for server in shown["servers"]] == [_SHOWN]
    assert refused.json()["reconnect_error"].startswith("x" * 270 + " HTTP 401 from https://mcp")
    assert "pa55" not in refused.text and "k3y" not in refused.text


async def test_the_banner_of_a_start_shows_an_address_without_its_secrets() -> None:
    seen: list[Any] = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content)["data"]["servers"])
        return httpx.Response(202)

    update = _acp_servers(_LOADED).startup_update()["params"]["update"]
    assert update["sessionUpdate"] == MCP_STARTUP_UPDATE
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(respond), base_url="http://server.invalid"
    ) as client:
        report = {"mcp_startup": update["servers"]}
        await post_session_report(client, session_id="conv_banner", report=report)
    assert seen[0] == {"docs": {"status": "failed", "error": _SHOWN}}


@pytest.mark.parametrize(
    ("said", "shown"),
    [
        ("HTTP 401", "HTTP 401"),
        ("fetch https://mcp.example.com/v1 failed", "fetch https://mcp.example.com/v1 failed"),
        ('at "wss://ada:p\'a"5@mcp.example.com" now', 'at "wss://mcp.example.com" now'),
        ("https://[::1]:8080/a#token=k3y", "https://[::1]:8080/a"),
        # JSON without white space holds several addresses.
        (
            '{"a":"https://mcp.example.com/a","b":"https://ada:pa55@example.com/b"}',
            '{"a":"https://mcp.example.com/a","b":"https://example.com/b"}',
        ),
        ("https://example.com/?next=https://example.org/&key=k3y", "https://example.com/"),
    ],
)
def test_only_the_secret_parts_of_an_address_go(said: str, shown: str) -> None:
    from omnigent._fork.copilot_mcp_errors import without_secrets

    assert without_secrets(said) == shown
