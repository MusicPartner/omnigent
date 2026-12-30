"""Copilot stores no memories of its own in a session that has Omnigent's memory."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from unittest.mock import AsyncMock

import pytest

from omnigent._fork.copilot_own_memory import without_memory_tools
from omnigent.inner.acp_executor import AcpAgentConfig, AcpExecutor
from omnigent.inner.copilot_executor import CopilotExecutor
from omnigent.runner.native import orchestration
from omnigent.spec.types import MEMORY_TOOL_NAMES, AgentSpec
from tests.inner.test_copilot_executor import _ev, _install_fake_copilot, _user
from tests.runner.test_fork_copilot_native_launch import start  # noqa: F401

OFF = "--excluded-tools=store_memory,vote_memory"
# A server that cannot search offers the other tools.
_MEMORY = [{"name": name} for name in sorted(MEMORY_TOOL_NAMES - {"memory_search"})]
# A tool of the person's own MCP server is not Omnigent's memory.
_OTHER = [{"name": "memory_search"}]


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        ([], OFF),
        (["--model", "m1"], OFF),
        (["--excluded-tools=web_fetch,sql"], "web_fetch,sql,store_memory,vote_memory"),
        (["--excluded-tools", "web_fetch", "sql", "--model", "m1"], "web_fetch,sql,store_memory"),
        (["--excluded-tools", "vote_memory"], "vote_memory,store_memory"),
    ],
)
def test_what_the_person_excludes_stays_excluded(given: list[str], expected: str) -> None:
    assert expected in without_memory_tools(given)


@pytest.mark.parametrize(
    ("opted_out", "has_memory", "off"),
    [(False, True, True), (False, False, False), (True, True, False), (None, False, True)],
)
async def test_the_terminal_follows_the_rule_of_claude_and_codex(
    start: Callable[..., Any],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    opted_out: bool | None,
    has_memory: bool,
    off: bool,
) -> None:
    for name, answer in (
        ("_session_memory_opted_out", opted_out),
        ("_session_has_omnigent_memory", has_memory),
    ):
        monkeypatch.setattr(orchestration, name, AsyncMock(return_value=answer))
    spec = await start(agent_spec=AgentSpec(spec_version=1, name="t"))
    assert (OFF in spec.args) is off


@pytest.mark.parametrize(
    ("command", "tools", "off"),
    [
        ("copilot --acp", _MEMORY, True),
        ("copilot --acp", _OTHER, False),
        ("goose", _MEMORY, False),
    ],
)
def test_the_acp_form_leaves_the_tools_out(
    command: str, tools: list[dict[str, Any]], off: bool
) -> None:
    executor = AcpExecutor(AcpAgentConfig(command=command))
    executor._omnigent_tools = tools
    _, argv = executor._sandbox_launch(())
    assert (OFF in argv) is off


@pytest.mark.parametrize(("tools", "off"), [(_MEMORY, True), (_OTHER, False)])
async def test_the_sdk_form_switches_the_memory_off(
    monkeypatch: pytest.MonkeyPatch, tools: list[dict[str, Any]], off: bool
) -> None:
    state = _install_fake_copilot(monkeypatch, [[_ev("ASSISTANT_MESSAGE", content="done")]])
    executor = CopilotExecutor(github_token="fixture-token")
    specs = [{**tool, "description": "", "parameters": {"type": "object"}} for tool in tools]
    try:
        _ = [event async for event in executor.run_turn([_user("hi")], specs, "")]
    finally:
        await executor.close()
    [options] = state["create_kwargs"]
    assert options.get("state") == ({"memory": {"enabled": False}} if off else None)
