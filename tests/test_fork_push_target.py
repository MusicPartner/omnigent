"""Exercise both pre-tool paths against a real, changing Git config."""

import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from omnigent.native.native_policy_hook import hook_payload_to_evaluation_request
from omnigent.policies.builtins.github import github_policy
from omnigent.runtime.harnesses._executor_adapter import ExecutorAdapter

_ALLOWED = "https://github.com/example/allowed"
_BLOCKED = "https://github.com/example/blocked"


@pytest.mark.parametrize("tool", ["Bash", "PowerShell"])
@pytest.mark.asyncio
async def test_push_target(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tool: str) -> None:
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "global"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")

    def git(*args: str) -> None:
        subprocess.run(["git", *args], cwd=tmp_path, check=True)

    git("init", "-q")
    git("remote", "add", "origin", _ALLOWED)
    policy = github_policy(write_repos=["example/allowed"], write_branches=["b"])
    relay = AsyncMock()
    adapter = SimpleNamespace(_executor=SimpleNamespace(_cwd=str(tmp_path)), _current_ctx=relay)

    async def check(command: str) -> str:
        args = {"command": command}
        if tool == "Bash":
            request = hook_payload_to_evaluation_request(
                "PreToolUse", {"cwd": str(tmp_path), "tool_name": tool, "tool_input": args}
            )
            assert request
            data = request["event"]["data"]
        else:
            await ExecutorAdapter._stable_policy_evaluator(
                adapter, "PHASE_TOOL_CALL", {"name": tool, "arguments": args}
            )
            data = relay.evaluate_policy.await_args.args[2]
        from omnigent.server.routes._sessions.helpers import Phase, _build_evaluation_context

        ctx = _build_evaluation_context(Phase.TOOL_CALL, data, {})
        verdict = policy({"type": "tool_call", "data": ctx.content})
        assert args == {"command": command}
        return verdict["result"] if verdict else "ALLOW"

    push = "git push -u origin b"
    assert await check(push) == "ALLOW"
    assert await check("git push origin other") == "DENY"
    for command in (
        "git push missing b",
        "git remote set-url origin X; git push origin b",
        "cd other; git push origin b",
    ):
        assert await check(command) == "ASK"
    git("remote", "set-url", "origin", _BLOCKED)
    assert await check(push) == await check(f"git push {_BLOCKED} b") == "DENY"
    git("config", "remote.origin.pushurl", _ALLOWED)
    assert await check(push) == "ALLOW"
    git("config", "--add", "remote.origin.pushurl", _BLOCKED)
    assert await check(push) == "ASK"
    git("config", "--unset-all", "remote.origin.pushurl")
    for rewrite in ("insteadOf", "pushInsteadOf"):
        key = f"url.{_ALLOWED}.{rewrite}"
        git("config", key, _BLOCKED)
        assert await check(push) == "ALLOW"
        git("config", "--unset", key)
