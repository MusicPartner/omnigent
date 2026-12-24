"""A push alias resolved on the host is judged by the server's GitHub policy.

Both ends run through upstream's own callers: the native hook commands or an SDK turn, then
the evaluate route. ``tests/test_fork_push_target.py`` holds the cases of the resolving itself.
"""

from __future__ import annotations

import asyncio
import io
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from omnigent.harnesses.claude_native import hook as claude_hook
from omnigent.harnesses.codex_native import hook as codex_hook
from omnigent.inner.codex_executor import CodexExecutor
from omnigent.inner.executor import TurnComplete
from omnigent.native import native_policy_hook
from omnigent.runtime import get_caps
from omnigent.runtime.caps import RuntimeCaps
from omnigent.runtime.harnesses._executor_adapter import ExecutorAdapter
from omnigent.runtime.harnesses._scaffold import PolicyVerdictPayload, TurnContext
from omnigent.server.schemas import CreateResponseRequest
from omnigent.spec.types import FunctionPolicySpec, FunctionRef
from tests.server.helpers import (
    create_session_for_agent,
    create_test_agent,
    policy_tool_call_request,
)

_PUSH = {"command": "git push origin b"}


def _from_native_hook(hook: Any, cwd: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The request the harness's ``evaluate-policy`` command posts for the push."""
    posted: list[dict[str, Any]] = []

    def post(_url: str, _headers: Any, request: dict[str, Any], *_: Any, **__: Any) -> Any:
        posted.append(request)
        return None, "not sent"

    monkeypatch.setattr(native_policy_hook, "post_evaluate_with_retry", post)
    monkeypatch.setattr(codex_hook, "post_evaluate_with_retry", post)
    state = SimpleNamespace(session_id="conv_push")
    monkeypatch.setattr(codex_hook, "read_bridge_state", lambda _dir: state)
    bridge_dir = cwd.parent / "bridge"
    bridge_dir.mkdir()
    relay = {"url": "http://127.0.0.1:9", "token": "t", "session_id": "conv_push"}
    (bridge_dir / "tool_relay.json").write_text(json.dumps(relay), encoding="utf-8")
    payload = {
        "hook_event_name": "PreToolUse",
        "tool_name": "Bash",
        "tool_input": _PUSH,
        "cwd": str(cwd),
    }
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    assert hook.main(["evaluate-policy", "--bridge-dir", str(bridge_dir)]) == 0
    [request] = posted
    return request


async def _from_sdk_turn(cwd: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The request a turn sends when its executor asks about the push."""
    asked: list[dict[str, Any]] = []

    async def run_turn(self: Any, **_kwargs: Any) -> Any:
        call = {"name": "Bash", "arguments": _PUSH, "_hook_cwd": str(cwd)}
        await self._policy_evaluator("PHASE_TOOL_CALL", call)
        yield TurnComplete(response="ok")

    async def evaluate_policy(_id: str, _phase: str, data: dict[str, Any]) -> PolicyVerdictPayload:
        asked.append(data)
        return PolicyVerdictPayload(action="POLICY_ACTION_ALLOW")

    monkeypatch.setattr(CodexExecutor, "run_turn", run_turn)
    adapter = ExecutorAdapter(executor_factory=lambda: CodexExecutor(codex_path="codex"))
    ctx = TurnContext("resp_push", asyncio.Queue(), asyncio.Event())
    monkeypatch.setattr(ctx, "evaluate_policy", evaluate_policy)
    await adapter.run_turn(CreateResponseRequest(model="agent", input="hi"), ctx)
    [data] = asked
    request = policy_tool_call_request()
    request["event"]["data"] = data
    return request


@pytest.mark.parametrize("source", ["claude-native", "codex-native", "sdk"])
@pytest.mark.asyncio
async def test_the_server_judges_the_address_the_host_resolved(
    client: httpx.AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, source: str
) -> None:
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "global"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    remote = "https://github.com/example/allowed"
    subprocess.run(["git", "remote", "add", "origin", remote], cwd=repo, check=True)
    if source == "sdk":
        request = await _from_sdk_turn(repo, monkeypatch)
    else:
        hook = claude_hook if source == "claude-native" else codex_hook
        request = _from_native_hook(hook, repo, monkeypatch)

    policy = FunctionPolicySpec(
        name="github",
        on=None,
        # An unresolved alias asks, and nobody answers here.
        ask_timeout=1,
        function=FunctionRef(
            path="omnigent.policies.builtins.github.github_policy",
            arguments={"write_repos": ["example/allowed"], "write_branches": ["b"]},
        ),
    )
    caps = RuntimeCaps(execution_timeout=get_caps().execution_timeout, default_policies=[policy])
    monkeypatch.setattr("omnigent.server.routes.sessions.get_caps", lambda: caps)
    agent = await create_test_agent(client)
    session_id = await create_session_for_agent(client, agent["id"])

    response = await client.post(f"/v1/sessions/{session_id}/policies/evaluate", json=request)

    assert response.json()["result"] == "POLICY_ACTION_ALLOW", response.text
