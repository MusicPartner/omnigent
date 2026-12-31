"""Exercise both pre-tool paths against a real, changing Git config."""

import subprocess
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from omnigent._fork import push_target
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
    # Only the end of the output, and how it went.
    "git push -u origin b 2>&1 | tail -5",
    "git push origin b 2>&1 | tail -n 5; git log --oneline -1",
    'git push origin b 2>&1 | Select-Object -Last 5; git status; echo "exit $LASTEXITCODE"',
    "git push origin b > push.log 2>&1; echo $?; tail -5 push.log",
    "git push origin b 2>&1 | Out-String; Get-Content push.log -Tail 5",
    "git push origin b && echo done",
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
    "git push origin b | sh",
    "git push origin b | tail -5 | sh",
    "git push origin b | tail -5; git push origin main",
    "git push origin b | tail -5; cd other; git push origin b",
    "git push origin b | tail -5 > .git/config",
    "git push origin b; echo x > .git/config",
    'git push origin b; echo "$(git push origin main)"',
    "git push origin b | Select-Object -Last (git push origin main)",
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


@pytest.mark.parametrize("tool", ["Bash", "PowerShell"])
@pytest.mark.parametrize(
    ("command", "verdict"),
    [
        (f"git -c submodule.recurse=true push {_ALLOWED} b", "ASK"),
        (f"git -c Submodule.Recurse push {_ALLOWED} b", "ASK"),
        (f"git -C . -c push.recurseSubmodules=on-demand push {_ALLOWED} b", "ASK"),
        (f"git --config-env=submodule.recurse=VALUE push {_ALLOWED} b", "ASK"),
        (f"git --config-env submodule.recurse=VALUE push {_ALLOWED} b", "ASK"),
        (f"git -c push.followTags=1 push {_ALLOWED} b", "ASK"),
        (f"git -c push.default=matching push {_ALLOWED}", "ASK"),
        (f"git --config-env=push.default=VALUE push {_ALLOWED}", "ASK"),
        (f"git -c remote.{_ALLOWED}.mirror=true push {_ALLOWED}", "ASK"),
        (f"git -c remote.{_ALLOWED}.push=b:main push {_ALLOWED}", "ASK"),
        # Another address, or a file with any of these settings.
        (f"git -c remote.{_ALLOWED}.pushurl={_BLOCKED} push {_ALLOWED} b", "ASK"),
        (f"git -c url.{_BLOCKED}.insteadOf={_ALLOWED} push {_ALLOWED} b", "ASK"),
        (f"git -c include.path=other push {_ALLOWED} b", "ASK"),
        (f"bash -c 'git -c submodule.recurse=true push {_ALLOWED} b'", "ASK"),
        # What the policy refuses stays refused.
        (f"git -c submodule.recurse=true push {_BLOCKED} b", "DENY"),
        (f"git -c submodule.recurse=true push -f {_ALLOWED} b", "DENY"),
        # Off, or no concern of the push; the last value counts.
        (f"git -c submodule.recurse=false push {_ALLOWED} b", "ALLOW"),
        (f"git -c submodule.recurse=1 -c push.recurseSubmodules=no push {_ALLOWED} b", "ALLOW"),
        (f"git -c push.recurseSubmodules=check push {_ALLOWED} b", "ALLOW"),
        (f"git -c push.default=matching push {_ALLOWED} b", "ALLOW"),
        (f"git -c user.name=submodule.recurse push {_ALLOWED} b", "ALLOW"),
        ("git -c submodule.recurse=true status", "ALLOW"),
    ],
)
def test_a_setting_on_the_command_line_counts_for_the_push(
    command: str, verdict: str, tool: str
) -> None:
    policy = github_policy(write_repos=["example/allowed"])
    result = policy(
        {"type": "tool_call", "data": {"name": tool, "arguments": {"command": command}}}
    )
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


async def test_claude_sdks_bash_hook_judges_each_push_in_its_own_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio
    from functools import partial

    import claude_agent_sdk as sdk

    from omnigent.inner.claude_sdk_executor import ClaudeSDKExecutor

    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "global"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    allowed, blocked = tmp_path / "allowed", tmp_path / "blocked"
    for folder, remote in ((allowed, _ALLOWED), (blocked, _BLOCKED)):
        folder.mkdir()
        for args in (("init", "-q"), ("remote", "add", "origin", remote)):
            subprocess.run(["git", *args], cwd=folder, check=True)
    together = asyncio.Barrier(2)

    def session(**settings: list[str]) -> SimpleNamespace:
        policy = github_policy(**settings)

        async def judge(_self: object, _phase: str, data: dict[str, object]) -> object:
            verdict = policy({"type": "tool_call", "data": data}) or {"result": "ALLOW"}
            action = f"POLICY_ACTION_{verdict['result']}"
            return SimpleNamespace(action=action, reason=verdict.get("reason", ""))

        evaluator = partial(push_target._sdk(judge, None), None)

        async def evaluate(phase: str, data: dict[str, object]) -> object:
            # Both hooks have started before either call is judged.
            await together.wait()
            return await evaluator(phase, data)

        executor = ClaudeSDKExecutor()
        executor._policy_evaluator = evaluate
        executor._elicitation_handler = AsyncMock(return_value=True)
        options = sdk.ClaudeAgentOptions()
        executor._install_bash_policy_hook(sdk, options)
        [matcher] = options.hooks["PreToolUse"]
        return SimpleNamespace(
            hook=matcher.hooks[0], card=executor._elicitation_handler, evaluator=evaluator
        )

    command = {"command": "git push origin b"}

    async def push(where: SimpleNamespace, folder: Path | None, arguments: object) -> str:
        payload = {"tool_name": "Bash", "tool_input": arguments, "cwd": folder and str(folder)}
        output = await where.hook(payload, "call", {})
        # In the task of the call: nothing of it is left for the next one.
        later = await where.evaluator("PHASE_TOOL_CALL", {"name": "Bash", "arguments": arguments})
        assert later.action != "POLICY_ACTION_ALLOW"
        return output.get("hookSpecificOutput", {}).get("permissionDecisionReason", "")

    first, second = (session(write_repos=["example/allowed"]) for _ in range(2))
    # Two calls of one session, then of two sessions, even with the same arguments object.
    for one, other in ((first, first), (first, second)):
        passed, refused = await asyncio.gather(
            push(one, allowed, command), push(other, blocked, command)
        )
        assert passed == ""
        assert "example/blocked" in refused
    first.card.assert_not_awaited()
    second.card.assert_not_awaited()

    # A call without a folder gets a card, whatever folder the other call has.
    passed, _ = await asyncio.gather(
        push(first, allowed, dict(command)), push(second, None, dict(command))
    )
    assert passed == ""
    first.card.assert_not_awaited()
    second.card.assert_awaited_once()

    unset = session()
    refused = await asyncio.gather(push(unset, allowed, command), push(unset, blocked, command))
    assert all(refused)
    unset.card.assert_not_awaited()


def _repository(folder: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    """Git in a new repository with one commit in *folder*, without the host's settings."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(folder / "global"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")

    def git(*args: str) -> None:
        subprocess.run(["git", *args], cwd=folder, check=True)

    git("init", "-q")
    author = ("-c", "user.name=t", "-c", "user.email=t@example.com")
    git(*author, "commit", "-q", "--allow-empty", "-m", "one")
    return git


def _is_resolved(command: str, cwd: Path) -> bool:
    data = {"name": "Bash", "arguments": {"command": command}}
    match = push_target._literal_push(data)
    assert match
    return push_target._TARGET in push_target._resolve(data, str(cwd), match)


@pytest.mark.parametrize(
    ("setting", "command", "resolved"),
    [
        (None, "git push origin", True),
        (None, "git push origin b", True),
        # Off, in each way that Git reads as off.
        (("push.followTags", "false"), "git push origin b", True),
        (("push.followTags", ""), "git push origin b", True),
        (("remote.origin.mirror", ""), "git push origin", True),
        (("remote.origin.mirror", "No"), "git push origin", True),
        (("push.recurseSubmodules", "check"), "git push origin b", True),
        (("push.recurseSubmodules", "no"), "git push origin b", True),
        (("push.default", "current"), "git push origin", True),
        # Which refs match counts only for a push that names none.
        (("push.default", "matching"), "git push origin b", True),
        (("push.default", "matching"), "git push -f origin", False),
        (("push.default", "matching"), "git push origin -q --no-verify", False),
        (("push.followTags", "1"), "git push origin b", False),
        (("remote.origin.mirror", "on"), "git push origin", False),
        (("remote.origin.push", "+b:refs/heads/main"), "git push origin", False),
        (("push.recurseSubmodules", "on-demand"), "git push origin b", False),
        (("push.recurseSubmodules", "only"), "git push origin b", False),
        (("submodule.recurse", "true"), "git push origin b", False),
        (("submodule.recurse", "false"), "git push origin b", True),
        (None, "git push origin --recurse-submodules on-demand b", False),
        # The setting of another remote.
        (("remote.other.mirror", "true"), "git push origin", True),
        # A local tag is pushed as a tag, and its name can be the remote's tag.
        (None, "git push origin v1", False),
        (None, "git push origin +v1", False),
        (None, "git push origin b v1:v1", False),
        (None, "git push origin b:v1", False),
        (None, "git push origin -d v1", False),
        # Here the policy itself reads a tag.
        (None, "git push origin tag v1", True),
        (None, "git push origin tag v1 v1", False),
        (None, "git push origin refs/heads/v1", True),
        # The value of an option is no ref.
        (None, "git push origin -o tag v1", False),
        (None, "git push origin --push-option tag v1", False),
        (None, "git push origin b -o v1", True),
        (("push.default", "matching"), "git push origin -o ci.skip", False),
        # ``old`` is a tag's folder, not a tag.
        (None, "git push origin old", True),
        (None, "git push origin old/v0", False),
    ],
)
def test_a_push_that_sends_something_else_than_it_names_is_not_resolved(
    setting: tuple[str, str] | None,
    command: str,
    resolved: bool,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    git = _repository(tmp_path, monkeypatch)
    git("config", "remote.origin.url", _ALLOWED)
    for tag in ("v1", "old/v0"):
        git("tag", tag)
    if setting:
        git("config", *setting)

    assert _is_resolved(command, tmp_path) is resolved


def test_a_setting_without_a_value_is_on_and_the_last_value_counts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    git = _repository(tmp_path, monkeypatch)
    git("config", "remote.origin.url", _ALLOWED)
    config = tmp_path / ".git" / "config"
    with config.open("a", encoding="utf-8") as file:
        file.write("[push]\n\tfollowTags\n")
    assert not _is_resolved("git push origin b", tmp_path)

    git("config", "--add", "push.followTags", "false")
    assert _is_resolved("git push origin b", tmp_path)

    # Two names of one setting.
    for lines, resolved in (
        ("[submodule]\n\trecurse\n", False),
        ("[push]\n\trecurseSubmodules = no\n", True),
    ):
        with config.open("a", encoding="utf-8") as file:
            file.write(lines)
        assert _is_resolved("git push origin b", tmp_path) is resolved


@pytest.mark.parametrize("folder", ["remotes", "branches"])
def test_a_remote_outside_the_configuration_is_not_resolved(
    folder: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Such a file can name the refs to push: a ``Push:`` line, or a branch after ``#``."""
    git = _repository(tmp_path, monkeypatch)
    file = tmp_path / ".git" / folder / "old"
    file.parent.mkdir(exist_ok=True)
    push = f"URL: {_ALLOWED}\nPush: refs/heads/b:refs/heads/main\n"
    file.write_text(push if folder == "remotes" else f"{_ALLOWED}#main\n", encoding="utf-8")
    assert not _is_resolved("git push old", tmp_path)

    # Git reads the file only while the configuration has no address.
    git("config", "remote.old.url", _ALLOWED)
    assert _is_resolved("git push old", tmp_path)
