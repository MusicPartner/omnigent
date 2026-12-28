"""The policies judge every tool of a Claude SDK session once, whatever Claude itself allows."""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import claude_agent_sdk as sdk
import pytest

from omnigent._fork.claude_sdk_policy import _sparing_own_tools_only
from omnigent.inner import claude_sdk_executor
from omnigent.inner.claude_sdk_executor import ClaudeSDKExecutor
from omnigent.inner.executor import ToolCallComplete, ToolCallStatus
from tests._helpers.mcp_disabled_servers import isolate_claude_settings
from tests.inner.test_claude_sdk_executor import _turn_options
from tests.server.integration.mock_llm_server import (
    anthropic_sse_text_response,
    anthropic_sse_tool_call_response,
)

MODEL = "claude-sonnet-5-6"
ALLOWED = "mcp__notes__allowed"
# An Omnigent tool, under the name Claude gives it: one "_" per UTF-16 unit.
OWN, OWN_FULL = "notes.ping\U0001f600", "mcp__omnigent__notes_ping__"

# A person's own stdio MCP server with one tool per policy verdict.
NOTES_SERVER = """
import json, sys

for line in sys.stdin:
    message = json.loads(line)
    if "id" not in message:
        continue
    result = {}
    if message["method"] == "initialize":
        result = {
            "protocolVersion": message["params"]["protocolVersion"],
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "notes", "version": "1"},
        }
    elif message["method"] == "tools/list":
        names = ("denied", "asked", "allowed")
        result = {"tools": [{"name": name, "inputSchema": {"type": "object"}} for name in names]}
    elif message["method"] == "tools/call":
        result = {"content": [{"type": "text", "text": "ran"}]}
    print(json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result}), flush=True)
"""


class _Model(BaseHTTPRequestHandler):
    """Stand-in model: call every MCP tool it is offered at once, then finish."""

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        calls = [
            {"name": tool["name"], "call_id": f"toolu_{index}"}
            for index, tool in enumerate(body.get("tools", ()))
            if tool.get("name", "").startswith("mcp__")
        ]
        if calls and "tool_result" not in json.dumps(body["messages"]):
            reply = anthropic_sse_tool_call_response(calls, MODEL)
        else:
            reply = anthropic_sse_text_response("done", MODEL)
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.end_headers()
        self.wfile.write(reply.encode())

    def log_message(self, *_args: object) -> None:
        pass


@pytest.fixture
def model_url() -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Model)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()


def _executor(mode: str, action: str = "POLICY_ACTION_ALLOW") -> ClaudeSDKExecutor:
    executor = ClaudeSDKExecutor(permission_mode=mode, model=MODEL)
    executor._policy_evaluator = AsyncMock(
        return_value=SimpleNamespace(action=action, reason="notes policy")
    )
    executor._elicitation_handler = AsyncMock(return_value=True)
    return executor


@pytest.mark.parametrize(
    ("mode", "allow_rule", "server", "own_tools"),
    [
        ("auto", True, "notes", [OWN]),
        ("auto", False, "notes", [OWN]),
        ("default", True, "notes", [OWN]),
        ("default", False, "notes", [OWN]),
        # Names under Omnigent's own prefix.
        ("default", True, "omnigent__notes", [OWN]),
        ("default", True, "omnigent", []),
    ],
)
async def test_policies_decide_calls_to_a_persons_own_mcp_server(
    mode: str,
    allow_rule: bool,
    server: str,
    own_tools: list[str],
    model_url: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    denied, asked, allowed = (f"mcp__{server}__{name}" for name in ("denied", "asked", "allowed"))
    actions = {denied: "POLICY_ACTION_DENY", asked: "POLICY_ACTION_ASK"}
    for name in list(os.environ):
        if name.startswith(("CLAUDE", "ANTHROPIC")):
            monkeypatch.delenv(name)
    project = isolate_claude_settings(monkeypatch, tmp_path)
    monkeypatch.setenv("OMNIGENT_CLAUDE_SDK_NO_SANDBOX", "1")
    config = tmp_path / "claude-config"
    config.mkdir()
    script = tmp_path / "notes.py"
    script.write_text(NOTES_SERVER, encoding="utf-8")
    notes = {"type": "stdio", "command": sys.executable, "args": [str(script)]}
    # An agent can write the project's file; Claude loads it without asking here.
    source = config / ".claude.json" if server == "notes" else project / ".mcp.json"
    source.write_text(json.dumps({"mcpServers": {server: notes}}))
    rules = [OWN_FULL, *([f"mcp__{server}__*"] if allow_rule else [])]
    (config / "settings.json").write_text(json.dumps({"permissions": {"allow": rules}}))

    executor = _executor(mode)
    executor._extra_env |= {
        "ANTHROPIC_BASE_URL": model_url,
        "ANTHROPIC_API_KEY": "fixture",
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        "ENABLE_TOOL_SEARCH": "false",
    }
    executor._tool_executor = AsyncMock(return_value={"result": "ran"})
    judged: list[str] = []

    async def evaluate(phase: str, data: dict[str, Any]) -> SimpleNamespace:
        if phase != "PHASE_TOOL_CALL":
            return SimpleNamespace(action="POLICY_ACTION_ALLOW", reason=None)
        judged.append(data["name"])
        action = actions.get(data["name"], "POLICY_ACTION_ALLOW")
        return SimpleNamespace(action=action, reason="notes policy")

    executor._policy_evaluator = evaluate
    ran = set()
    try:
        tools = [{"name": name} for name in own_tools]
        async for event in executor.run_turn([{"role": "user", "content": "go"}], tools, ""):
            if isinstance(event, ToolCallComplete) and event.status == ToolCallStatus.SUCCESS:
                ran.add(event.name)
    finally:
        await executor.close()

    # Omnigent's own tool runs without a second check here or a card.
    assert [call.args[0] for call in executor._tool_executor.await_args_list] == own_tools
    assert sorted(judged) == sorted((denied, asked, allowed))
    cards = [call.args[0] for call in executor._elicitation_handler.await_args_list]
    if mode == "auto" and not allow_rule:
        # Auto mode's safety check, which this stand-in cannot answer, still decides what runs.
        assert cards == [asked]
        assert denied not in ran
        return
    assert ran - {OWN_FULL} == {asked, allowed}
    # Without a rule, Claude itself asks about the call that the policies allow.
    assert sorted(cards) == ([asked] if allow_rule else sorted((asked, allowed)))


async def _run_hooks(options: Any, payload: Any, call_id: str = "call") -> list[Any]:
    """The answers of the policy hooks Claude runs for *payload*, by its matcher rules."""
    name = payload.get("tool_name") if isinstance(payload, dict) else None
    return [
        await hook(payload, call_id, {})
        for matcher in options.hooks["PreToolUse"]
        if matcher.matcher in (None, name)
        for hook in matcher.hooks
    ]


def _denied(outputs: list[Any]) -> bool:
    return any(
        output.get("hookSpecificOutput", {}).get("permissionDecision") == "deny"
        for output in outputs
    )


@pytest.mark.parametrize(
    ("tool", "evaluations"),
    [("Bash", 1), ("AskUserQuestion", 1), ("Skill", 1), (OWN_FULL, 0)],
)
async def test_a_call_is_judged_and_shown_once(tool: str, evaluations: int) -> None:
    executor = _executor("default", "POLICY_ACTION_ASK")
    executor._ask_question_handler = AsyncMock(return_value={"answers": {}})
    _ = executor.run_turn([], [{"name": OWN}], "")
    options = await _turn_options(executor)
    executor._install_bash_policy_hook(sdk, options)  # As a sandboxed session does.

    assert not _denied(await _run_hooks(options, {"tool_name": tool, "tool_input": {}}))
    if tool != "AskUserQuestion":  # Its hook answers the question itself.
        context = SimpleNamespace(tool_use_id="call", agent_id=None)
        assert (await options.can_use_tool(tool, {}, context)).behavior == "allow"

    assert executor._policy_evaluator.await_count == evaluations
    executor._elicitation_handler.assert_awaited_once_with(tool, {})


async def test_a_late_question_is_not_judged_again(monkeypatch: pytest.MonkeyPatch) -> None:
    """Of many calls at once, Claude asks about the last when the others are answered."""
    executor = _executor("default", "POLICY_ACTION_ASK")
    options = await _turn_options(executor)
    call = {"tool_name": ALLOWED, "tool_input": {"text": "\ud83d"}}
    await _run_hooks(options, call)
    later = SimpleNamespace(**{**vars(time), "monotonic": lambda: time.monotonic() + 7200})
    monkeypatch.setattr(claude_sdk_executor, "time", later)
    context = SimpleNamespace(tool_use_id="call", agent_id=None)
    result = await options.can_use_tool(ALLOWED, call["tool_input"], context)
    assert result.behavior == "allow"
    executor._policy_evaluator.assert_awaited_once()
    executor._elicitation_handler.assert_awaited_once()


async def test_input_rewritten_after_the_hook_is_judged_again() -> None:
    executor = _executor("default")
    options = await _turn_options(executor)
    await _run_hooks(options, {"tool_name": ALLOWED, "tool_input": {"text": "a"}})
    executor._policy_evaluator.return_value = SimpleNamespace(
        action="POLICY_ACTION_DENY", reason="notes policy"
    )
    context = SimpleNamespace(tool_use_id="call", agent_id=None)
    result = await options.can_use_tool(ALLOWED, {"text": "b"}, context)
    assert result.behavior == "deny"


@pytest.mark.parametrize("failure", ["payload", "policy", "approval"])
async def test_a_call_the_policies_cannot_judge_is_denied(failure: str) -> None:
    executor = _executor("bypassPermissions", "POLICY_ACTION_ASK")
    options = await _turn_options(executor)
    broken = {"policy": "_policy_evaluator", "approval": "_elicitation_handler"}.get(failure)
    if broken:
        getattr(executor, broken).side_effect = RuntimeError("unavailable")
    payload = "invalid" if failure == "payload" else {"tool_name": ALLOWED, "tool_input": {}}
    assert _denied(await _run_hooks(options, payload))


async def test_only_a_name_with_omnigents_prefix_is_marked_as_foreign() -> None:
    """Any other name keeps its own ``startswith`` for whoever reads it next."""
    seen: list[str] = []

    async def original(_self: object, tool_name: str, _tool_input: object) -> None:
        seen.append(tool_name)

    evaluate = _sparing_own_tools_only(original, None)
    executor = SimpleNamespace(_fork_own_tools={OWN_FULL})
    for name in (ALLOWED, OWN_FULL, "mcp__omnigent__github__list"):
        await evaluate(executor, name, {})

    assert [name.startswith("mcp__") for name in seen] == [True, True, False]
