"""An API caller's own tool never carries a name that Codex's hook leaves to the server."""

from __future__ import annotations

from typing import Any

import pytest

from omnigent.runner import create_runner_app, tool_dispatch
from omnigent.spec.types import AgentSpec, LocalToolInfo, ToolRuntime
from tests._helpers.polling import poll_until_async
from tests.budgets import budget
from tests.runner.conftest import _FakeProcessManager, _runner_client, _ScriptedHarnessClient, _sse
from tests.runner.helpers import NullServerClient


class _Server(NullServerClient):
    def __init__(self) -> None:
        self.notes: list[tuple[str, dict[str, Any]]] = []

    async def post(self, url: str, **kwargs: Any) -> Any:
        body = kwargs.get("json") or {}
        if body.get("type") == "external_conversation_item":
            self.notes.append((url, body["data"]["item_data"]))
        return await super().post(url, **kwargs)


def _tool(name: str) -> dict[str, Any]:
    return {"type": "function", "function": {"name": name, "parameters": {"type": "object"}}}


def _own_tool(name: str) -> LocalToolInfo:
    return LocalToolInfo(
        name=name,
        path=None,
        language="python",
        parameters={"type": "object"},
        runtime=ToolRuntime.CLIENT,
    )


async def _turn(spec: AgentSpec, *callers: str) -> tuple[list[dict[str, Any]], _Server]:
    """The tools that the harness gets in one turn, and the server that the runner talked to."""
    harness = _ScriptedHarnessClient(
        [
            _sse({"type": "response.created", "response": {"id": "resp_1"}}),
            _sse({"type": "response.completed", "response": {"id": "resp_1"}}),
        ]
    )
    server = _Server()

    async def resolve(_agent_id: str, _session_id: str | None = None) -> AgentSpec:
        return spec

    app = create_runner_app(
        process_manager=_FakeProcessManager(harness),  # type: ignore[arg-type]
        spec_resolver=resolve,
        server_client=server,  # type: ignore[arg-type]
    )
    message = {
        "type": "message",
        "role": "user",
        "agent_id": "agent",
        "model": "test-agent",
        "content": [{"type": "input_text", "text": "hi"}],
        "tools": [_tool(name) for name in callers],
    }
    async with _runner_client(app) as client:
        response = await client.post("/v1/sessions/conv_1/events", json=message)
        assert response.status_code == 202, response.text
        await poll_until_async(
            lambda: bool(harness.posted_bodies) and not app.state.active_turns,
            timeout_s=budget(5),
        )
    [body] = harness.posted_bodies
    return body.get("tools") or [], server


@pytest.mark.parametrize("name", ["load_skill", "sys_x"])
@pytest.mark.parametrize("own_tools", [[], [_own_tool("load_skill")]], ids=["plain", "clash"])
async def test_a_callers_tool_with_a_reserved_name_is_left_out(
    name: str, own_tools: list[LocalToolInfo], caplog: pytest.LogCaptureFixture
) -> None:
    spec = AgentSpec(spec_version=1, name="agent", local_tools=own_tools)

    tools, server = await _turn(spec, name, "caller_tool")

    # An agent with a tool named ``load_skill`` of its own gets none of Omnigent's tools.
    assert ("ToolManager schema build failed" in caplog.text) is bool(own_tools)
    assert _tool("caller_tool") in tools
    assert _tool(name) not in tools
    assert f"left out the caller's tools {name} of session conv_1" in caplog.text
    [(url, note)] = server.notes
    assert url == "/v1/sessions/conv_1/events"
    assert (note["code"], note["level"]) == ("caller_tool_name_reserved", "info")
    assert f": {name}." in note["message"]


async def test_other_tools_of_the_caller_stay_without_a_note() -> None:
    tools, server = await _turn(
        AgentSpec(spec_version=1, name="agent"), "caller__say", "web_fetch"
    )

    assert [tool for tool in tools if tool in (_tool("caller__say"), _tool("web_fetch"))] == [
        _tool("caller__say"),
        _tool("web_fetch"),
    ]
    assert server.notes == []


async def test_a_callers_tool_named_like_one_of_an_mcp_server_is_left_out() -> None:
    flat = {"type": "function", "name": "echo__say", "parameters": {}}
    body: dict[str, Any] = {"tools": [_tool("echo__say"), _tool("caller__say"), "no tool"]}

    shaped = await tool_dispatch.shape_turn_browser_tools(
        [flat], body, server_client=None, agent_spec=None
    )

    assert shaped == [flat]
    assert body["tools"] == [_tool("caller__say"), "no tool"]
