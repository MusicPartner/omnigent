"""Sandboxed tools and terminals of a Claude SDK session use its project's connection."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from omnigent.inner.claude_model_access import ClaudeModelAccess
from omnigent.inner.datamodel import OSEnvSandboxSpec, OSEnvSpec
from omnigent.project_connections import ENFORCED_FAMILIES_LABEL_KEY, ProjectConnectionError
from omnigent.runner import create_runner_app, harness_connection
from omnigent.runner.harness_connection import terminal_model_access
from omnigent.runner.managed_connection_delivery import DeliveredConnection
from omnigent.runner.resource_registry import SessionResourceRegistry
from omnigent.runner.tool_dispatch import _execute_os_env_tool
from omnigent.runtime.launch_contributions import note_session_labels
from omnigent.spec.types import AgentSpec, ApiKeyAuth, ExecutorSpec
from omnigent.terminals.registry import TerminalRegistry
from tests._helpers.managed_route import forget_sessions, routed_labels
from tests._helpers.mcp_disabled_servers import isolate_claude_settings
from tests._helpers.providers import isolate_provider_resolution

CID = "0123456789abcdef0123456789abcdef"
KEY = "sk-fixture-1234567890"
HOST = ("https://api.anthropic.com", "host-token")
AGENT = ("https://api.anthropic.com", "sk-agent")
GATEWAY = ("https://gateway.example.com/anthropic", KEY)


def _delivered(**changes: Any) -> DeliveredConnection:
    gateway = {"anthropic_base_url": GATEWAY[0], **changes}
    return DeliveredConnection(CID, "https://gateway.example.com/v1", KEY, **gateway)


class _Broker:
    """The server's answer for the session's connection; ``None`` when it stores no key."""

    delivers: DeliveredConnection | None = None

    async def fetch(self, *_args: Any, **_kwargs: Any) -> DeliveredConnection:
        if self.delivers is None:
            raise ProjectConnectionError("declined")
        return self.delivers


@pytest.fixture
def broker(monkeypatch: pytest.MonkeyPatch) -> _Broker:
    """Session ``s1`` is routed, and its key comes from the returned broker."""
    answers = _Broker()
    monkeypatch.setattr(
        harness_connection.prepare_route, "__kwdefaults__", {"fetch": answers.fetch}
    )
    monkeypatch.setenv("RUNNER_SERVER_URL", "http://server.example.com")
    note_session_labels("s1", routed_labels("claude", CID))
    return answers


@pytest.fixture(autouse=True)
def project(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Path]:
    """A project folder on a host with its own Claude token, in the environment and settings."""
    isolate_provider_resolution(monkeypatch, tmp_path / "config")
    folder = isolate_claude_settings(monkeypatch, tmp_path)
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL", "CLAUDE_CODE_OAUTH_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", HOST[1])
    settings = tmp_path / "claude-config" / "settings.json"
    settings.parent.mkdir()
    settings.write_text(json.dumps({"env": {"ANTHROPIC_AUTH_TOKEN": HOST[1]}}))
    yield folder
    forget_sessions()


def _spec(folder: Path, **executor: Any) -> AgentSpec:
    config = {"harness": "claude-sdk"}
    return AgentSpec(
        spec_version=1,
        name="agent",
        executor=ExecutorSpec(type="omnigent", config=config, **executor),
        os_env=OSEnvSpec(cwd=str(folder), sandbox=OSEnvSandboxSpec(type="linux_bwrap")),
    )


def _used(access: ClaudeModelAccess | None) -> tuple[str, str]:
    assert access is not None
    return access.base_url, access.credential()


@pytest.mark.parametrize(
    ("enforced", "agent_key", "expected"),
    [(True, False, GATEWAY), (False, False, GATEWAY), (False, True, AGENT)],
    ids=["enforced", "optional", "optional-but-the-agent-names-a-key"],
)
async def test_the_access_is_the_one_the_sessions_worker_has(
    enforced: bool, agent_key: bool, expected: tuple[str, str], project: Path, broker: _Broker
) -> None:
    broker.delivers = _delivered(enforced=enforced)
    auth = {"auth": ApiKeyAuth(api_key="sk-agent")} if agent_key else {}
    assert _used(await terminal_model_access("s1", _spec(project, **auth))) == expected


async def test_a_session_without_a_connection_keeps_the_hosts_access(project: Path) -> None:
    note_session_labels("s1", {})
    for session_id in ("s1", "unknown", None):
        assert _used(await terminal_model_access(session_id, _spec(project))) == HOST
    other = await terminal_model_access("s1", _spec(project), effective_harness="codex")
    assert other is None


async def test_a_passthrough_connection_keeps_the_persons_own_login(
    project: Path, tmp_path: Path, broker: _Broker
) -> None:
    login = {"CLAUDE_CODE_OAUTH_TOKEN": "own-login", "ANTHROPIC_AUTH_TOKEN": HOST[1]}
    (tmp_path / "claude-config" / "settings.json").write_text(json.dumps({"env": login}))
    broker.delivers = _delivered(auth_mode="subscription_passthrough")
    access = await terminal_model_access("s1", _spec(project))
    assert _used(access) == (GATEWAY[0], "own-login")


@pytest.mark.parametrize("case", ["no-key", "agent-names-a-key", "enforced-later"])
async def test_tools_are_refused_where_the_worker_is(
    case: str, project: Path, broker: _Broker
) -> None:
    auth = {}
    if case == "enforced-later":
        note_session_labels("s1", {ENFORCED_FAMILIES_LABEL_KEY: "claude"})
    elif case == "agent-names-a-key":
        broker.delivers = _delivered()
        auth = {"auth": ApiKeyAuth(api_key="sk-agent")}
    with pytest.raises(ProjectConnectionError):
        await terminal_model_access("s1", _spec(project, **auth))


async def test_a_shell_tool_gets_the_connection(
    project: Path, monkeypatch: pytest.MonkeyPatch, broker: _Broker
) -> None:
    broker.delivers = _delivered()
    environment = Mock()
    environment.read = AsyncMock(return_value={"content": "ok"})
    create = Mock(return_value=environment)
    monkeypatch.setattr("omnigent.inner.os_env.create_os_environment", create)
    await _execute_os_env_tool(
        "sys_os_read",
        {"path": "notes.txt"},
        agent_spec=_spec(project),
        conversation_id="s1",
        runner_workspace=project,
    )
    assert _used(create.call_args.kwargs["model_access"]) == GATEWAY


@pytest.mark.parametrize("routed", [True, False])
async def test_a_terminal_opened_before_the_session_init_asks_the_server(
    routed: bool, project: Path, broker: _Broker
) -> None:
    """The runner knows no labels yet: without the server's word it would use the host's login."""
    broker.delivers = _delivered()
    forget_sessions()

    async def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/info":
            assert routed, "one read of the session is enough without a connection"
            return httpx.Response(200, json={"features": {"project_connections": True}})
        labels = routed_labels("claude", CID) if routed else {}
        body = {"id": "s1", "agent_id": "a1", "harness": "claude-sdk", "labels": labels}
        return httpx.Response(200, json=body)

    terminals = TerminalRegistry()
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(answer), base_url="http://server.example.com"
    ) as server:
        create_runner_app(
            resource_registry=SessionResourceRegistry(terminal_registry=terminals),
            terminal_registry=terminals,
            server_client=server,
            spec_resolver=AsyncMock(return_value=_spec(project)),
        )
        resolve = terminals.model_access_resolver
        assert resolve is not None
        assert _used(await resolve("s1", project)) == (GATEWAY if routed else HOST)
