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
# Nothing beside the push can change its remote or its folder.
_HARMLESS_COMPANY = (
    "$env:PYTHONUTF8='1'; git push -u origin b",
    '$env:PYTHONUTF8 = "1"\ngit push -u origin b',
    "PYTHONUTF8=1 git push -u origin b",
    "export PYTHONUTF8=1 && git push -u origin b",
    "git push -u origin b 2>&1",
    "git push origin b > push.log 2>&1",
    "git push origin b 2>$null",
    "$env:PYTHONUTF8='1'; git push -u origin b 2>&1",
    "git status --short; git push origin b; git log -1 --oneline",
    "git remote -v && git push origin b 2>/dev/null",
)
_UNRESOLVED = (
    # Variables that Git reads, or that choose which Git runs.
    "$env:GIT_DIR='../other/.git'; git push origin b",
    "$env:GIT_CONFIG_GLOBAL='x'; git push origin b",
    "GIT_CONFIG_COUNT=1 git push origin b",
    "$env:USERPROFILE='x'; git push origin b",
    "HOME=x git push origin b",
    "$env:PATH='x'; git push origin b",
    # A value that runs something, or that PowerShell ends earlier than it looks.
    "$env:PYTHONUTF8=$(git remote set-url origin X); git push origin b",
    '$env:PYTHONUTF8="$(cd other)"; git push origin b',
    "LANG='a&git remote set-url origin X&echo ' && git push origin b",
    'LANG="a|b" git push origin b',
    "$env:PYTHONUTF8='1\u2019; cd other; \u2018'; git push origin b",
    # Output that can land in a Git configuration file.
    "git log --output=.git/config; git push origin b",
    "git log --outpu=.git/config; git push origin b",
    "git log {--output=.git/config,-1}; git push origin b",
    "git diff > .git/config; git push origin b",
    "git push origin b > .git/config",
    # Anything else beside the push.
    "git status; cd other; git push origin b",
    "git remote add x X; git push origin b",
    "git config remote.origin.url X; git push origin b",
    "git fetch; git push origin b",
    "git branch b; git push origin b",
    "git push origin b; git push origin main",
    "git push origin b | tee push.log",
    "git status & git push origin b",
)


@pytest.mark.parametrize(
    ("refs", "verdict"),
    [
        ("tag v1", "DENY"),
        ("b tag v1", "DENY"),
        ("-d tag v1", "DENY"),
        ("tags/v1", "DENY"),
        ("b tags/v1", "DENY"),
        ("HEAD:tags/v1", "DENY"),
        ("refs/*", "DENY"),
        ("refs/*:refs/*", "DENY"),
        ("refs/t*", "DENY"),
        ("tags", "ALLOW"),
        ("fix/tags/v1", "ALLOW"),
        ("refs/heads/*", "ALLOW"),
        # Every branch may be written here; with ``write_branches`` a person is asked.
        ("--all", "ALLOW"),
    ],
)
def test_each_spelling_of_a_tag_is_a_tag_to_push(refs: str, verdict: str) -> None:
    policy = github_policy(write_repos=["example/allowed"])
    arguments = {"command": f"git push {_ALLOWED} {refs}"}
    result = policy({"type": "tool_call", "data": {"name": "Bash", "arguments": arguments}})
    assert (result["result"] if result else "ALLOW") == verdict


@pytest.mark.parametrize(
    "harness", ["claude-native", "codex-native", "claude", "codex", "copilot", "acp"]
)
@pytest.mark.asyncio
async def test_push_target(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, harness: str) -> None:
    from functools import partial

    from omnigent.harnesses.codex_native.windows_hook_dialect import apply_platform_tool_names
    from omnigent.inner.acp_executor import AcpAgentConfig, AcpExecutor
    from omnigent.inner.claude_sdk_executor import ClaudeSDKExecutor
    from omnigent.inner.codex_sdk_policy_hook import CodexPolicyGate
    from omnigent.inner.copilot_tool_hook import EvaluatedToolCalls, build_pre_tool_use_hook

    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "global"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    start, other = tmp_path / "start", tmp_path / "other"

    def git(*args: str, cwd: Path = start) -> None:
        subprocess.run(["git", *args], cwd=cwd, check=True)

    for directory, remote in ((start, _ALLOWED), (other, _BLOCKED)):
        directory.mkdir()
        git("init", "-q", cwd=directory)
        git("remote", "add", "origin", remote, cwd=directory)
    policy = github_policy(write_repos=["example/allowed"], write_branches=["b", "main"])
    relay = AsyncMock()
    relay.evaluate_policy.return_value = SimpleNamespace(action="POLICY_ACTION_ALLOW")
    executor = (
        object.__new__(ClaudeSDKExecutor)
        if harness == "claude"
        else AcpExecutor(AcpAgentConfig(command="agent"))
    )
    executor._cwd = str(start)
    adapter = SimpleNamespace(_executor=executor, _current_ctx=relay)
    executor._policy_evaluator = partial(ExecutorAdapter._stable_policy_evaluator, adapter)
    executor._elicitation_handler = executor._elicitation_choice_handler = None
    if harness == "claude":
        options = SimpleNamespace()
        executor._install_bash_policy_hook(SimpleNamespace(HookMatcher=SimpleNamespace), options)
        bash = options.hooks["PreToolUse"][0].hooks[0]
    elif harness == "copilot":
        hook = build_pre_tool_use_hook(
            lambda: executor._policy_evaluator, frozenset, EvaluatedToolCalls()
        )

    async def check(command: str, cwd: Path | None = start, tool: str = "Bash") -> str:
        args = {"command": command}
        payload = {"tool_name": tool, "tool_input": args}
        if cwd:
            payload["cwd"] = str(cwd)
        if harness.endswith("-native"):
            request = hook_payload_to_evaluation_request("PreToolUse", payload)
            assert request
            if harness == "codex-native":
                request = apply_platform_tool_names(request)
            data = request["event"]["data"]
        else:
            relay.reset_mock()
            if harness == "claude":
                await bash(payload, None, None)
            elif harness == "codex":
                await CodexPolicyGate(executor).decide(payload)
            elif harness == "copilot":
                call = {"toolName": "powershell", "toolArgs": args}
                if cwd:
                    call["workingDirectory"] = str(cwd)
                await hook(call, None)
            else:
                await executor._decide_permission(
                    {"toolCall": {"title": "PowerShell", "kind": "execute", "rawInput": args}}
                )
            relay.evaluate_policy.assert_awaited_once()
            data = relay.evaluate_policy.await_args.args[2]
            assert "_hook_cwd" not in data
        from omnigent.server.routes._sessions.helpers import Phase, _build_evaluation_context

        ctx = _build_evaluation_context(Phase.TOOL_CALL, data, {})
        verdict = policy({"type": "tool_call", "data": ctx.content})
        assert args == {"command": command}
        return verdict["result"] if verdict else "ALLOW"

    await check("cd ../other")
    assert await check("git push origin main", None) == "ASK"
    if harness == "acp":
        return
    assert await check("git push origin main", other) == "DENY"
    assert await check("git push origin main", Path("other")) == "ASK"
    push = "git push -u origin b"
    assert await check(push) == "ALLOW"
    assert await check("git push origin other") == "DENY"
    for command in (
        "git push missing b",
        "git remote set-url origin X; git push origin b",
        "cd other; git push origin b",
    ):
        assert await check(command) == "ASK"
    for command in _HARMLESS_COMPANY:
        assert await check(command) == "ALLOW", command
    for command in _UNRESOLVED:
        assert await check(command) != "ALLOW", command
    if harness == "claude-native":
        # In Bash the ``*`` stands for every file of the folder, like one named ``+main``.
        to_log = "git push origin b *> C:/logs/push.log"
        assert await check(to_log, tool="PowerShell") == "ALLOW"
        assert await check(to_log) != "ALLOW"
    for key in ("remote.origin.push", "remote.origin.mirror", "push.followTags"):
        git("config", key, "true")
        assert await check(push) == "ASK", key
        git("config", "--unset", key)
    git("remote", "set-url", "origin", _BLOCKED)
    assert await check(push) == await check(f"git push {_BLOCKED} b") == "DENY"
    for command in _HARMLESS_COMPANY:
        assert await check(command) == "DENY", command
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
