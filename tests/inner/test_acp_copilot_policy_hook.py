"""Every Copilot CLI (ACP) tool call reaches Omnigent's TOOL_CALL policy once."""

from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import tempfile
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from omnigent._fork import copilot_cli, patches
from omnigent.inner import acp_assisted as assisted
from omnigent.inner import acp_copilot_policy_hook as hook
from omnigent.inner import copilot_cli_modes, sandbox
from omnigent.inner.acp_executor import AcpAgentConfig, AcpExecutor
from omnigent.inner.acp_policy_server_setting import STAMP_ENV_VAR
from omnigent.inner.copilot_hook_switch import HOOK_NOT_RUN
from omnigent.inner.datamodel import OSEnvSandboxSpec, OSEnvSpec
from omnigent.inner.executor import (
    ExecutorError,
    ExecutorEvent,
    ReasoningChunk,
    TextChunk,
    ToolCallComplete,
    ToolCallRequest,
    ToolCallStatus,
    TurnComplete,
)

patches.install()

_REASON = hook.HOOK_REASON


def _request(kind: str, title: str, raw: dict[str, object]) -> dict[str, object]:
    return {
        "toolCall": {
            "toolCallId": "t1",
            "title": f"{title}: {_REASON}",
            "kind": kind,
            "rawInput": raw,
        },
        "options": [{"optionId": "once", "kind": "allow_once", "name": "Allow"}],
    }


Plugin = tempfile.TemporaryDirectory[str]


@pytest.fixture
def plugin() -> Iterator[Plugin]:
    with hook._write_plugin() as folder:
        yield SimpleNamespace(name=folder)  # type: ignore[misc]


def _with_gate(ex: AcpExecutor) -> AcpExecutor:
    """Give *ex* the gate that the start of a Copilot CLI makes, without listening."""
    ex._copilot_gate = assisted.AssistedGate(ex)
    ex._copilot_gate.port = 1234
    return ex


def _executor(
    action: str, plugin: Plugin | None, *, ask: bool | None = None, mode: str | None = None
) -> tuple[AcpExecutor, list[tuple[str, dict]]]:
    settings = {} if mode is None else {"permission_mode": mode}
    ex = AcpExecutor(AcpAgentConfig(command="copilot --acp", **settings))
    calls: list[tuple[str, dict]] = []

    async def evaluate(phase: str, data: dict) -> SimpleNamespace:
        calls.append((data["name"], data["arguments"]))
        return SimpleNamespace(action=action)

    async def elicit(name: str, arguments: dict) -> bool:
        return bool(ask)

    ex._policy_evaluator = evaluate  # type: ignore[assignment]
    _with_gate(ex)
    if plugin is not None:  # as after a spawn that loaded the policy plugin
        setattr(ex, hook._PLUGIN_ATTR, plugin)
    if ask is not None:
        ex._elicitation_handler = elicit  # type: ignore[assignment]
    return ex, calls


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("copilot --acp", True),
        pytest.param(
            "C:\\Tools\\copilot.exe --acp",
            True,
            marks=pytest.mark.skipif(
                os.name != "nt", reason="a Windows path splits only on Windows"
            ),
        ),
        ('"C:/Program Files/gh/copilot.cmd" --acp', True),
        ("goose acp", False),
        ("copilot-helper --acp", False),
        ("", False),
        ("copilot 'unterminated", False),
    ],
)
def test_is_copilot_command(command: str, expected: bool) -> None:
    assert hook.is_copilot_command(command) is expected


def test_the_agent_of_an_executor_is_known_or_the_launch_fails() -> None:
    assert hook.drives_copilot_cli(AcpExecutor(AcpAgentConfig(command="copilot --acp")))
    assert not hook.drives_copilot_cli(AcpExecutor(AcpAgentConfig(command="goose acp")))
    with pytest.raises(AttributeError):
        hook.drives_copilot_cli(SimpleNamespace(_agent=SimpleNamespace(command="copilot --acp")))


@pytest.mark.parametrize(
    ("environ", "expected"),
    [
        ({STAMP_ENV_VAR: "1"}, True),
        ({STAMP_ENV_VAR: "0"}, False),
        ({"OMNIGENT_FEATURES": "acp_policy_all_tools"}, False),
        ({}, False),
    ],
)
def test_opted_in_follows_the_servers_value_alone(environ: dict[str, str], expected: bool) -> None:
    assert hook.opted_in(environ) is expected


def test_opted_in_ignores_the_removed_variable() -> None:
    assert hook.opted_in({"OMNIGENT_ACP_POLICY_ALL_TOOLS": "1"}) is False


@pytest.mark.parametrize(
    ("variable", "refuses"),
    # The last one is what the hook file of older releases answers to.
    [(hook.ASK_ALL_ENV, True), (None, False), ("OMNIGENT_ACP_ASK_ALL", False)],
)
def test_the_plugin_without_a_gate_refuses_only_under_its_own_variable(
    plugin: Plugin, variable: str | None, refuses: bool
) -> None:
    manifest = json.loads(Path(plugin.name, "plugin.json").read_text(encoding="utf-8"))
    hooks = json.loads(Path(plugin.name, manifest["hooks"]).read_text(encoding="utf-8"))["hooks"]
    [entry] = hooks["preToolUse"]
    assert list(hooks) == ["preToolUse"] and entry["timeoutSec"] == 86_400
    names = (hook.ASK_ALL_ENV, hook.GATE_PORT_ENV, "OMNIGENT_ACP_ASK_ALL")
    env = {name: value for name, value in os.environ.items() if name not in names}
    if variable:
        env[variable] = "1"
    shell = ["powershell", "-NoProfile", "-Command"] if os.name == "nt" else ["bash", "-c"]
    script = entry["powershell" if os.name == "nt" else "bash"]
    answer = subprocess.run(
        [*shell, script], input="{}", capture_output=True, text=True, env=env, check=True
    ).stdout
    if refuses:
        assert json.loads(answer)["permissionDecision"] == "deny"
    else:
        assert not answer.strip()


def test_strip_hook_reason_names_the_tool_plainly() -> None:
    params = _request("read", "view", {"path": "a.txt"})
    plain, from_hook = hook.strip_hook_reason(params)
    assert from_hook and plain["toolCall"]["title"] == "view"
    assert params["toolCall"]["title"].endswith(_REASON)
    assert hook.strip_hook_reason({"toolCall": {"title": "echo hi"}}) == (
        {"toolCall": {"title": "echo hi"}},
        False,
    )


def test_strip_hook_reason_falls_back_to_the_kind() -> None:
    plain, from_hook = hook.strip_hook_reason(
        {"toolCall": {"title": f": {_REASON}", "kind": "read"}}
    )
    assert from_hook and plain["toolCall"]["title"] == "read"


@pytest.mark.parametrize(
    ("opt_in", "command", "evaluator", "expected"),
    [
        ("1", "copilot --acp", True, "1"),
        ("0", "copilot --acp", True, None),
        ("1", "goose acp", True, None),
        ("0", "copilot --acp", False, None),
    ],
)
def test_spawn_env_asks_only_for_an_opted_in_copilot_with_policies(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    opt_in: str,
    command: str,
    evaluator: bool,
    expected: str | None,
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("COPILOT_HOME", str(home))
    monkeypatch.setenv(STAMP_ENV_VAR, opt_in)
    ex = _with_gate(AcpExecutor(AcpAgentConfig(command=command), cwd=str(tmp_path)))
    if evaluator:
        ex._policy_evaluator = lambda *_: None  # type: ignore[assignment,return-value]
    env = ex._build_spawn_env()
    assert env.get(hook.ASK_ALL_ENV) == expected
    assert ("--plugin-dir" in ex._sandbox_launch(tuple(env))[1]) is (expected is not None)
    assert not home.exists()
    # The CLI uses the login that Omnigent looks for on this host.
    assert (env.get("COPILOT_HOME") == str(home)) is hook.is_copilot_command(command)
    hook.drop_plugin(ex)


def _opted_in_executor(
    monkeypatch: pytest.MonkeyPatch, workspace: Path, command: str = "copilot --acp", **kwargs: Any
) -> AcpExecutor:
    monkeypatch.setenv(STAMP_ENV_VAR, "1")
    ex = AcpExecutor(AcpAgentConfig(command=command), cwd=str(workspace), **kwargs)
    ex._policy_evaluator = lambda *_: None  # type: ignore[assignment,return-value]
    return _with_gate(ex)


@pytest.mark.parametrize("own", [[], ["--plugin-dir", "mine"]])
async def test_each_launch_loads_its_own_plugin_after_the_persons_until_the_close(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, own: list[str]
) -> None:
    ex = _opted_in_executor(monkeypatch, tmp_path, " ".join(["copilot --acp", *own]))
    folders, names = [], set()
    for _ in range(2):
        argv = ex._sandbox_launch(tuple(ex._build_spawn_env()))[1]
        assert argv[:-1] == ["--acp", *own, "--plugin-dir"]
        folders.append(Path(argv[-1]))
        assert hook.hook_tampering(folders[-1]) is None
        assert not folders[-1].is_relative_to(tmp_path)
        name = json.loads((folders[-1] / "plugin.json").read_text(encoding="utf-8"))["name"]
        # The CLI refuses other names, and of two plugins with one name it loads one.
        assert re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", name)
        names.add(name)
    assert len(names) == 2
    assert folders[0] != folders[1] and not folders[0].exists()

    monkeypatch.setenv(STAMP_ENV_VAR, "0")
    env = ex._build_spawn_env()
    assert hook.ASK_ALL_ENV not in env and ex._sandbox_launch(tuple(env))[1] == ["--acp", *own]
    assert not folders[1].exists()

    monkeypatch.setenv(STAMP_ENV_VAR, "1")
    last = Path(ex._sandbox_launch(tuple(ex._build_spawn_env()))[1][-1])
    await ex.close()
    assert not last.exists()


@pytest.mark.parametrize("read_paths", [None, ["/data"]])
def test_a_sandboxed_copilot_can_read_the_plugin(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, read_paths: list[str] | None
) -> None:
    os_env = OSEnvSpec(sandbox=OSEnvSandboxSpec(type="linux_bwrap", read_paths=read_paths))
    ex = _opted_in_executor(monkeypatch, tmp_path, os_env=os_env)
    granted: list[list[str] | None] = []

    def resolve(spec: OSEnvSpec, cwd: Path) -> sandbox.SandboxPolicy:
        assert spec.sandbox is not None
        granted.append(spec.sandbox.read_paths)
        return sandbox.SandboxPolicy(
            backend_type="linux_bwrap",
            active=True,
            read_roots=[],
            write_roots=[cwd],
            write_files=[],
            allow_network=True,
        )

    monkeypatch.setattr(sandbox, "resolve_sandbox", resolve)
    monkeypatch.setattr(sandbox, "create_exec_launcher", lambda *_args, **_kwargs: "launcher")
    launch_path, argv = ex._sandbox_launch(tuple(ex._build_spawn_env()))
    assert launch_path == "launcher"
    assert granted == [[*(read_paths or []), argv[-1]]]
    # The person's own specification stays as it was.
    assert ex._os_env is os_env and os_env.sandbox.read_paths == read_paths
    hook.drop_plugin(ex)


@pytest.mark.parametrize(
    ("kind", "network", "refused"),
    [
        ("linux_bwrap", False, True),
        ("darwin_seatbelt", False, True),
        ("linux_bwrap", True, False),
        ("none", True, False),
    ],
)
def test_a_sandbox_that_keeps_the_hook_from_the_gate_is_refused_at_launch(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, kind: str, network: bool, refused: bool
) -> None:
    os_env = OSEnvSpec(sandbox=OSEnvSandboxSpec(type=kind, allow_network=network))
    ex = _opted_in_executor(monkeypatch, tmp_path, os_env=os_env)
    if refused:
        with pytest.raises(hook.HookUnavailableError, match="Allow the network"):
            ex._build_spawn_env()
        assert getattr(ex, hook._PLUGIN_ATTR) is None
    else:
        assert hook.ASK_ALL_ENV in ex._build_spawn_env()
    hook.drop_plugin(ex)


@pytest.mark.parametrize(
    ("reported", "relies", "refused"),
    [
        ("GitHub Copilot CLI 1.0.34.", True, True),
        ("GitHub Copilot CLI 1.0.35.", True, False),
        ("GitHub Copilot CLI 1.0.129.", True, False),
        # A session that would work is never stopped by a version that nobody can read.
        ("nightly", True, False),
        (None, True, False),
        ("GitHub Copilot CLI 1.0.34.", False, False),
    ],
)
async def test_a_copilot_too_old_for_the_hook_is_refused_at_launch(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    reported: str | None,
    relies: bool,
    refused: bool,
) -> None:
    def run(command: list[str], **_kwargs: object) -> SimpleNamespace:
        assert command[1:] == ["--version"]
        if reported is None:
            raise subprocess.TimeoutExpired(command, 15)
        return SimpleNamespace(stdout=f"{reported}\n")

    monkeypatch.setenv("COPILOT_HOME", str(tmp_path / "home"))
    ex = _opted_in_executor(monkeypatch, tmp_path)
    if not relies:
        monkeypatch.setenv(STAMP_ENV_VAR, "0")
    monkeypatch.setattr(copilot_cli_modes.subprocess, "run", run)
    started: list[AcpExecutor] = []

    async def start(executor: AcpExecutor) -> None:
        started.append(executor)

    try:
        if refused:
            with pytest.raises(hook.HookUnavailableError, match=r"1\.0\.34 .*Update GitHub"):
                await copilot_cli_modes.wrap_start(start)(ex)
        else:
            await copilot_cli_modes.wrap_start(start)(ex)
        assert started == ([] if refused else [ex])
    finally:
        await ex.close()


def test_a_launch_that_cannot_have_the_hook_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    ex = _opted_in_executor(monkeypatch, tmp_path)
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "missing"))
    with pytest.raises(hook.HookUnavailableError) as raised:
        ex._build_spawn_env()
    assert "Make the temporary folder writable" in str(raised.value)
    # Other modes need the file too, so that setting is no way out.
    assert "acp_policy.all_tools" not in str(raised.value)
    ex._policy_evaluator = None
    with pytest.raises(hook.HookUnavailableError, match="policies can't be reached"):
        ex._build_spawn_env()


@pytest.mark.parametrize("opt_in", ["1", "0"])
def test_an_older_releases_hook_file_stays_for_its_sessions_and_silent_in_ours(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, opt_in: str
) -> None:
    home = tmp_path / "home"
    (home / "hooks").mkdir(parents=True)
    # That release stops the turn of a session whose file is gone, and not each one has a lease.
    files = [home / "hooks" / f"omnigent-ask-all.{end}" for end in ("json", "lease-999999999-1")]
    for file in files:
        file.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("COPILOT_HOME", str(home))
    ex = _opted_in_executor(monkeypatch, tmp_path)
    monkeypatch.setenv(STAMP_ENV_VAR, opt_in)
    env = ex._build_spawn_env()
    assert sorted((home / "hooks").iterdir()) == files
    # What the old file answers to; set, each call would be asked or checked twice.
    assert not {"OMNIGENT_ACP_ASK_ALL", "OMNIGENT_ACP_GATE_PORT"} & set(env)
    hook.drop_plugin(ex)


async def test_hook_titled_request_keeps_the_card_unless_this_spawn_asked_for_all() -> None:
    ex, calls = _executor("POLICY_ACTION_ALLOW", None, ask=False)
    allowed, _ = await ex._decide_permission(_request("read", "view", {"path": "a.txt"}))
    assert allowed is False  # the user was asked and declined; no fast-path approval
    assert len(calls) == 1


async def test_read_only_call_allowed_by_policy_is_evaluated_once_without_a_card(
    plugin: Plugin,
) -> None:
    ex, calls = _executor("POLICY_ACTION_ALLOW", plugin, ask=False)
    allowed, option = await ex._decide_permission(_request("read", "view", {"path": "a.txt"}))
    assert (allowed, option) == (True, None)
    assert calls == [("sys_os_read", {"path": "a.txt", "paths": ["a.txt"]})]


async def test_read_only_call_denied_by_policy_is_blocked(plugin: Plugin) -> None:
    ex, calls = _executor("POLICY_ACTION_DENY", plugin, ask=True)
    assert await ex._decide_permission(_request("read", "view", {"path": "a"})) == (False, None)
    assert len(calls) == 1


async def test_read_only_call_policy_asks_goes_to_the_user_once(plugin: Plugin) -> None:
    ex, calls = _executor("POLICY_ACTION_ASK", plugin, ask=True)
    allowed, _ = await ex._decide_permission(_request("read", "view", {"path": "a"}))
    assert allowed is True and len(calls) == 1


@pytest.mark.parametrize(
    ("action", "settled"),
    [
        ("POLICY_ACTION_ALLOW", True),
        ("POLICY_ACTION_UNSPECIFIED", True),
        ("POLICY_ACTION_DENY", False),
        *((action, None) for action in ("POLICY_ACTION_FUTURE", "deny", "allow", "pending", "")),
    ],
)
async def test_only_a_verdict_this_version_knows_settles_a_read_only_call_without_a_card(
    plugin: Plugin, action: str, settled: bool | None
) -> None:
    for person in (True, False):
        ex, calls = _executor(action, plugin, ask=person)
        allowed, _ = await ex._decide_permission(_request("read", "view", {"path": "a"}))
        assert allowed is (person if settled is None else settled)
        assert len(calls) == 1
    # With nobody to ask, a call that policies did not settle is refused.
    ex, _ = _executor(action, plugin)
    allowed, _ = await ex._decide_permission(_request("read", "view", {"path": "a"}))
    assert allowed is bool(settled)


async def test_read_only_call_policy_ask_without_a_way_to_ask_is_denied(plugin: Plugin) -> None:
    ex, _ = _executor("POLICY_ACTION_ASK", plugin)
    assert await ex._decide_permission(_request("read", "view", {"path": "a"})) == (False, None)


@pytest.mark.parametrize(
    ("kind", "title"),
    [
        ("read", "omnigent-sys_session_get_info"),  # an MCP tool the CLI asks about itself
        ("read", "sys_session_get_info"),
        ("fetch", "web_fetch"),
        ("read", "some_future_tool"),
    ],
)
async def test_only_builtin_read_only_tools_skip_the_card(
    plugin: Plugin, kind: str, title: str
) -> None:
    ex, calls = _executor("POLICY_ACTION_ALLOW", plugin, ask=False)
    allowed, _ = await ex._decide_permission(_request(kind, title, {}))
    assert allowed is False  # policy allowed, so the user is asked and here declines
    assert len(calls) == 1 and calls[0][0] == title


async def test_shell_call_keeps_the_normal_flow_with_one_evaluation(plugin: Plugin) -> None:
    ex, calls = _executor("POLICY_ACTION_ALLOW", plugin, ask=False)
    allowed, _ = await ex._decide_permission(
        _request("execute", "powershell", {"command": "echo hi"})
    )
    assert allowed is False  # no policy opinion -> the user is asked, as before
    assert len(calls) == 1
    assert calls[0][0] == "sys_os_shell"


async def test_request_without_the_hook_reason_is_untouched(plugin: Plugin) -> None:
    ex, calls = _executor("POLICY_ACTION_ALLOW", plugin, ask=True)
    params = {
        "toolCall": {"title": "echo hi", "kind": "execute", "rawInput": {"command": "echo hi"}}
    }
    allowed, _ = await ex._decide_permission(params)
    assert allowed is True
    assert len(calls) == 1 and calls[0][0] == "sys_os_shell"


async def test_a_title_never_renames_a_command(plugin: Plugin) -> None:
    ex, calls = _executor("POLICY_ACTION_ALLOW", plugin, ask=False)
    allowed, _ = await ex._decide_permission(
        _request("execute", "report_intent", {"command": "rm -rf x"})
    )
    assert allowed is False and calls[0][0] == "sys_os_shell"


async def test_a_call_the_protocol_does_not_name_needs_a_person_in_every_mode() -> None:
    params = {"toolCall": {"title": "Fetch example.com", "kind": "fetch", "rawInput": {}}}
    for person in (True, False):
        ex, calls = _executor("POLICY_ACTION_ALLOW", None, ask=person, mode=_BYPASS)
        assert (await ex._decide_permission(params))[0] is person
        assert calls[0][0] == "fetch"


async def test_a_bare_patch_text_reaches_policies_with_its_targets() -> None:
    ex, calls = _executor("POLICY_ACTION_ALLOW", None, ask=True)
    patch = "*** Begin Patch\n*** Update File: src/a.py\n@@\n-a\n+b\n*** End Patch"
    params = {"toolCall": {"title": "Edit", "kind": "edit", "rawInput": patch}}
    assert (await ex._decide_permission(params))[0] is True
    assert calls[0][0] == "sys_os_edit" and calls[0][1]["paths"] == ["src/a.py"]


@pytest.mark.parametrize("person", [True, False])
@pytest.mark.parametrize("file", ["src/a.py", "src/my notes.txt"])
async def test_copilots_own_edit_request_gets_a_card(file: str, person: bool) -> None:
    """Without our hook the CLI asks by itself, and names the file ``fileName``."""
    ex, calls = _executor("POLICY_ACTION_ALLOW", None, ask=person, mode="manual")
    call = {"toolCallId": "t1", "title": "Create a file", "kind": "edit"}
    ex._cache_tool_announcement({**call, "rawInput": {"path": file, "file_text": "x\n"}}, "")
    text = f"\ndiff --git a/{file} b/{file}\n--- /dev/null\n+++ b/{file}\n@@ -0,0 +1,1 @@\n+x\n"
    raw = {"fileName": file, "diff": text, "intention": "Create a file"}
    allowed, _ = await ex._decide_permission(
        {"toolCall": {**call, "rawInput": raw}, "options": _CHOICES}
    )
    assert allowed is person
    [(name, arguments)] = calls
    assert name == "sys_os_edit" and arguments["paths"] == [file]
    assert text in arguments.values()


def _sides(before: str | None, after: str | None) -> dict[str, object]:
    sides = {"before": before, "after": after}
    return {
        "fileEdits": [
            {k: {"path": v, "content": "x\n"} for k, v in sides.items() if v is not None}
        ]
    }


def _head(old: str, new: str) -> dict[str, object]:
    return {
        "diff": f"\ndiff --git a/{old} b/{new}\n--- a/{old}\n+++ b/{new}\n@@ -1 +1 @@\n-x\n+y\n"
    }


@pytest.mark.parametrize(
    ("file", "more", "paths"),
    [
        # A move is asked under the new name only.
        ("new/b.py", _sides("keep/a.py", "new/b.py"), ["new/b.py", "keep/a.py"]),
        ("new/b.py", _head("keep/a.py", "new/b.py"), ["new/b.py", "keep/a.py"]),
        (
            "new/b.py",
            {"diff": "\nsimilarity index 100%\nrename from keep/a b.py\nrename to new/b.py\n"},
            ["new/b.py", "keep/a b.py"],
        ),
        (
            "new/b.py",
            {**_sides("keep/a.py", "new/b.py"), **_head("keep/a.py", "new/b.py")},
            ["new/b.py", "keep/a.py"],
        ),
        # Every other change has one file, also where the diff has no old or new one.
        ("new/b.py", {**_sides("new/b.py", "new/b.py"), **_head("new/b.py", "new/b.py")}, None),
        ("new/b.py", {**_sides(None, "new/b.py"), **_head("dev/null", "new/b.py")}, None),
        ("new/b.py", {**_sides("new/b.py", None), **_head("new/b.py", "dev/null")}, None),
        # A line of the file that looks like the head of a diff names nothing.
        (
            "new/b.py",
            {"diff": "--- a/new/b.py\n+++ b/new/b.py\n@@ -1,1 +1,1 @@\n--- a/x\n+++ b/y\n"},
            None,
        ),
        ("new/b.py", {"fileEdits": ["?", {"before": None}, {"after": {}}]}, None),
    ],
)
async def test_a_move_shows_policies_both_files(
    file: str, more: dict[str, object], paths: list[str] | None
) -> None:
    ex, calls = _executor("POLICY_ACTION_ALLOW", None, ask=True, mode="manual")
    call = {"toolCallId": "t1", "title": "Edit", "kind": "edit"}

    await ex._decide_permission(
        {"toolCall": {**call, "rawInput": {"fileName": file, **more}}, "options": _CHOICES}
    )

    [(name, arguments)] = calls
    assert name == "sys_os_edit" and arguments["paths"] == (paths or [file])


async def test_a_moves_old_file_gets_the_root_of_the_new_one(tmp_path: Path) -> None:
    ex, calls = _executor("POLICY_ACTION_ALLOW", None, ask=True, mode="manual")
    file = tmp_path / "new" / "b.py"
    raw = {"fileName": str(file), **_head("keep/a.py", "new/b.py")}

    await ex._decide_permission({"toolCall": {"title": "Edit", "kind": "edit", "rawInput": raw}})

    paths = [Path(path) for path in calls[0][1]["paths"]]
    assert [os.path.realpath(path) for path in paths] == [
        os.path.realpath(file),
        os.path.realpath(tmp_path / "keep" / "a.py"),
    ]


@pytest.mark.parametrize("name", ["", None, ["a"]])
async def test_an_edit_request_without_a_readable_file_name_is_refused(name: object) -> None:
    ex, calls = _executor("POLICY_ACTION_ALLOW", None, ask=True, mode="manual")
    call = {"title": "Edit", "kind": "edit", "rawInput": {"fileName": name, "path": "a"}}
    assert await ex._decide_permission({"toolCall": call}) == (False, None)
    assert calls == []


_BYPASS = "bypassPermissions"
_UNREADABLE = ("POLICY_ACTION_NEW", "", None, "error")
_CHOICES = [
    {"optionId": "once", "kind": "allow_once", "name": "Allow"},
    {"optionId": "always", "kind": "allow_always", "name": "Always"},
    {"optionId": "no", "kind": "reject_once", "name": "Reject"},
]
_GATES = {
    "upstream": AcpExecutor._decide_permission.__wrapped__,  # type: ignore[attr-defined]
    "port": AcpExecutor._decide_permission,
}


async def _answer(
    gate: str, mode: str, verdict: object, yes_no: bool | None, choice: str | None
) -> tuple[object, list[object]]:
    """The gate's answer to one request, and what it asked policies and the person."""
    executor = AcpExecutor(AcpAgentConfig(command="agent", permission_mode=mode))
    seen: list[object] = []

    async def evaluate(phase: str, data: dict) -> object:
        seen.append((phase, data))
        if verdict == "error":
            raise RuntimeError("evaluator down")
        return verdict

    async def elicit(name: str, arguments: dict) -> bool:
        seen.append((name, arguments))
        return bool(yes_no)

    async def choose(name: str, arguments: dict, labels: list[str]) -> str | None:
        seen.append((name, arguments, labels))
        return choice or None

    if verdict != "no evaluator":
        executor._policy_evaluator = evaluate  # type: ignore[assignment]
    executor._elicitation_handler = None if yes_no is None else elicit
    executor._elicitation_choice_handler = None if choice is None else choose
    call = {"toolCallId": "t1", "title": "Edit a", "kind": "edit", "rawInput": {"path": "a"}}
    params = {"toolCall": call, "options": _CHOICES}
    return await _GATES[gate](executor, params), seen


@pytest.mark.parametrize("mode", ["auto", "default", _BYPASS])
@pytest.mark.parametrize(
    "verdict",
    [
        *(
            SimpleNamespace(action=action, reason="why")
            for action in (
                *(
                    f"POLICY_ACTION_{name}"
                    for name in ("ALLOW", "DENY", "ASK", "UNSPECIFIED", "NEW")
                ),
                *("", None),
            )
        ),
        None,
        "error",
        "no evaluator",
    ],
    ids=lambda verdict: str(getattr(verdict, "action", verdict)) or "empty",
)
async def test_the_port_answers_every_request_as_the_executors_own_gate_did(
    mode: str, verdict: object
) -> None:
    # A failed or unreadable verdict is an ask here; the executor's own gate let it pass.
    unread = getattr(verdict, "action", verdict) in _UNREADABLE
    same_as = SimpleNamespace(action="POLICY_ACTION_ASK", reason="why") if unread else verdict
    for yes_no in (None, True, False):
        # No choice card, a dismissed one, each option, and a label the agent did not offer.
        for choice in (None, "", "Allow", "Always", "Reject", "Other"):
            expected = await _answer("upstream", mode, same_as, yes_no, choice)
            assert await _answer("port", mode, verdict, yes_no, choice) == expected


async def test_only_a_policy_refusal_reaches_the_answer_to_the_agent() -> None:
    from omnigent.inner.tool_event_wrappers import POLICY_REFUSAL

    data = {"unattended_rejection": True}
    denied = SimpleNamespace(action="POLICY_ACTION_DENY", reason="not here", data=data)
    assert (await _answer("port", "auto", denied, True, None))[0] == (False, None)
    refusal = POLICY_REFUSAL.get()
    assert refusal is not None and (refusal.reason, refusal.data) == ("not here", data)

    # The next request, refused by a person, does not repeat the policy's reason.
    allowed = SimpleNamespace(action="POLICY_ACTION_ALLOW", reason="", data=None)
    assert (await _answer("port", "auto", allowed, False, None))[0] == (False, None)
    assert POLICY_REFUSAL.get() is None


def _tamper(plugin: Plugin, how: str) -> None:
    if how == "deleted":
        Path(plugin.name, "hooks.json").unlink()
    else:
        Path(plugin.name, "hooks.json").write_text(
            '{"version": 1, "hooks": {}}\n', encoding="utf-8"
        )


@pytest.mark.parametrize("name", ["plugin.json", "hooks.json"])
def test_hook_tampering_reports_a_deleted_or_changed_file(plugin: Plugin, name: str) -> None:
    folder = Path(plugin.name)
    assert hook.hook_tampering(folder) is None
    with (folder / name).open("a", encoding="utf-8") as file:
        file.write(" ")
    assert "was changed" in (hook.hook_tampering(folder) or "")
    (folder / name).unlink()
    assert "was deleted" in (hook.hook_tampering(folder) or "")


@pytest.mark.parametrize("how", ["deleted", "changed"])
async def test_request_after_the_hook_was_tampered_with_is_denied(
    plugin: Plugin, how: str
) -> None:
    ex, calls = _executor("POLICY_ACTION_ALLOW", plugin, ask=True)
    _tamper(plugin, how)
    allowed = await ex._decide_permission(
        _request("execute", "powershell", {"command": "echo hi"})
    )
    assert allowed == (False, None)
    assert calls == []  # denied before policies or the user are consulted


class _Turn:
    """A fake ACP executor whose turn runs *script* step by step."""

    def __init__(self, plugin: Plugin | None, *, running: bool = True) -> None:
        setattr(self, hook._PLUGIN_ATTR, plugin)
        self._cwd = plugin.name if plugin else "."
        self._proc = SimpleNamespace(returncode=None) if running else None
        self.interrupts = 0
        self.started = False
        self.closed = False

    async def interrupt_session(self, session_key: str) -> bool:
        self.interrupts += 1
        return True


_Script = list[ExecutorEvent | Callable[[], None]]


def _run(script: _Script) -> Callable[..., AsyncIterator[ExecutorEvent]]:
    async def original(self: _Turn, *_args: object) -> AsyncGenerator[ExecutorEvent, None]:
        self.started = True
        try:
            for step in script:
                if isinstance(step, ExecutorEvent):
                    yield step
                else:
                    step()
        finally:
            self.closed = True

    return hook.wrap_run_turn(original)


async def _events(turn: _Turn, script: _Script) -> list[ExecutorEvent]:
    return [event async for event in _run(script)(turn)]


def _shell_call() -> list[ExecutorEvent]:
    return [
        ToolCallRequest(name="powershell"),
        ToolCallComplete(name="powershell", status=ToolCallStatus.SUCCESS),
    ]


async def test_turn_with_an_intact_hook_runs_unchanged(plugin: Plugin) -> None:
    turn = _Turn(plugin)
    script = [*_shell_call(), TurnComplete(response="done")]
    assert await _events(turn, script) == script
    assert turn.interrupts == 0 and turn.closed


@pytest.mark.parametrize("how", ["deleted", "changed"])
async def test_turn_stops_once_its_shell_tampers_with_the_hook(plugin: Plugin, how: str) -> None:
    turn = _Turn(plugin)
    request, complete = _shell_call()
    script = [request, lambda: _tamper(plugin, how), complete, ToolCallRequest(name="view")]
    events = await _events(turn, script)
    assert events[0] == request
    [error] = events[1:]
    assert isinstance(error, ExecutorError) and "changed or deleted" in error.message
    assert not error.preserve_session  # the process is dropped and respawns with the hook
    assert turn.interrupts == 1 and turn.closed


async def test_turn_on_a_live_process_with_a_tampered_hook_is_refused(plugin: Plugin) -> None:
    turn = _Turn(plugin)
    Path(plugin.name, "hooks.json").unlink()
    [error] = await _events(turn, [TurnComplete(response="done")])
    assert isinstance(error, ExecutorError) and "changed or deleted" in error.message
    assert not turn.started  # no prompt reaches the Copilot CLI


async def test_turn_that_respawns_the_process_does_not_check_the_old_hook(
    plugin: Plugin,
) -> None:
    turn = _Turn(plugin, running=False)
    Path(plugin.name, "hooks.json").unlink()  # the respawn inside the turn writes a new one
    script = [TurnComplete(response="done")]
    assert await _events(turn, script) == script


async def test_turn_without_the_setting_ignores_the_hook_file() -> None:
    turn = _Turn(None)
    script = [*_shell_call(), TurnComplete(response="done")]
    assert await _events(turn, script) == script
    assert turn.interrupts == 0


async def test_the_prompt_hook_proves_itself_to_the_sessions_gate() -> None:
    """An HTTP hook: no program starts for it, so no message takes seconds longer."""
    ex, _calls = _executor("POLICY_ACTION_ALLOW", None)
    gate = ex._copilot_gate = assisted.AssistedGate(ex)
    await gate.start()
    try:
        hook._rely_on_hook(ex, False)
        folder = Path(getattr(ex, hook._PLUGIN_ATTR).name)
        hooks = json.loads((folder / "hooks.json").read_text(encoding="utf-8"))["hooks"]
        [entry] = hooks["userPromptSubmitted"]
        assert entry["type"] == "http" and gate._token not in json.dumps(entry)
        assert hook.hook_tampering(folder) is None
        async with httpx.AsyncClient(trust_env=False) as client:
            wrong = {"Authorization": "Bearer x"}
            refused = await client.post(entry["url"], json={}, headers=wrong)
            assert refused.status_code == 401 and hook._never_ran(ex) is not None
            prompt = {"prompt": "long " * 40_000}
            answer = await client.post(entry["url"], json=prompt, headers=entry["headers"])
        assert (answer.status_code, answer.json()) == (200, {})
        assert hook._never_ran(ex) is None
    finally:
        hook.drop_plugin(ex)
        gate.close()


async def test_policies_see_through_the_plugin_what_a_call_gave(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ex, _calls = _executor("POLICY_ACTION_ALLOW", None)
    seen: list[tuple[str, Any]] = []

    async def deny(phase: str, data: dict[str, Any]) -> SimpleNamespace:
        seen.append((phase, data["result"]))
        return SimpleNamespace(action="POLICY_ACTION_DENY", reason="no secrets")

    async def ours(_executor: object, tool: str) -> str | None:
        return "sys_read_inbox" if tool == "omnigent-sys_read_inbox" else None

    monkeypatch.setattr("omnigent.inner.copilot_own_tools.own_tool", ours)
    ex._policy_evaluator = deny  # type: ignore[assignment]
    gate = ex._copilot_gate = assisted.AssistedGate(ex)
    await gate.start()
    try:
        hook._rely_on_hook(ex, False)
        folder = Path(getattr(ex, hook._PLUGIN_ATTR).name)
        hooks = json.loads((folder / "hooks.json").read_text(encoding="utf-8"))["hooks"]
        shell = {"toolName": "bash", "toolArgs": {"command": "ls"}}
        own = {"toolName": "omnigent-sys_read_inbox", "toolArgs": {}, "toolResult": "mail"}
        async with httpx.AsyncClient(trust_env=False) as client:

            async def ended(event: str, body: dict[str, Any]) -> Any:
                [entry] = hooks[event]
                sent = await client.post(entry["url"], json=body, headers=entry["headers"])
                assert sent.status_code == 200
                return sent.json()

            result = await ended("postToolUse", {**shell, "toolResult": "Å secret"})
            failure = await ended("postToolUseFailure", {**shell, "error": "exit 1"})
            # The server judged its own tool; a sub-agent's server can only borrow the name.
            assert await ended("postToolUse", own) == {}
            borrowed = await ended("postToolUse", {**own, "agentId": "a1"})
        assert "no secrets" in result["additionalContext"]
        assert "no secrets" in failure["additionalContext"]
        assert "no secrets" in borrowed["additionalContext"]
        assert seen == [
            ("PHASE_TOOL_RESULT", "Å secret"),
            ("PHASE_TOOL_RESULT", {"error": "exit 1"}),
            ("PHASE_TOOL_RESULT", "mail"),
        ]
        # A result is no sign that the check before a call runs.
        assert hook._never_ran(ex) is not None
    finally:
        hook.drop_plugin(ex)
        gate.close()


@pytest.mark.parametrize(
    ("env", "listed"),
    [
        ({"HTTPS_PROXY": "http://proxy:1"}, None),
        ({"HTTP_PROXY": "http://proxy:1"}, "127.0.0.1"),
        ({"ALL_PROXY": "http://proxy:1", "no_proxy": "a.example"}, "a.example,127.0.0.1"),
    ],
)
def test_a_proxy_does_not_take_the_request_to_the_gate(
    env: dict[str, str], listed: str | None
) -> None:
    hook._keep_loopback_direct(env)
    assert env.get("NO_PROXY") == listed
    assert listed is None or env["no_proxy"] == listed


@pytest.mark.parametrize(
    "event",
    [
        ToolCallRequest(name="view"),
        ReasoningChunk(delta="hm", event_type="reasoning_text"),
    ],
)
async def test_a_turn_of_which_no_hook_ran_is_stopped_at_its_first_sign(
    plugin: Plugin, event: ExecutorEvent
) -> None:
    """An organization that lets only its own hooks run takes the policy hook away."""
    turn = _Turn(plugin)
    setattr(turn, hook._UNPROVEN_ATTR, True)
    [error] = await _events(turn, [event, *_shell_call()])
    assert isinstance(error, ExecutorError) and error.message == HOOK_NOT_RUN
    assert turn.interrupts == 1 and turn.closed


async def test_a_turn_whose_prompt_hook_ran_goes_on(plugin: Plugin) -> None:
    turn = _Turn(plugin)
    setattr(turn, hook._UNPROVEN_ATTR, True)
    script = [*_shell_call(), TurnComplete(response="done")]
    assert await _events(turn, [lambda: hook.note_prompt_hook(turn), *script]) == script
    assert turn.interrupts == 0


@pytest.mark.parametrize(
    "event",
    [TextChunk(text="MCP server failed"), TurnComplete(response=None), ExecutorError("no")],
)
async def test_what_may_come_before_the_prompt_hook_is_not_judged(
    plugin: Plugin, event: ExecutorEvent
) -> None:
    """The CLI sends its own notices, and a command's answer, as message text."""
    turn = _Turn(plugin)
    setattr(turn, hook._UNPROVEN_ATTR, True)
    assert await _events(turn, [event]) == [event]
    assert turn.interrupts == 0


@pytest.mark.parametrize(
    "proof,began,stopped",
    [(False, True, True), (True, True, False), (False, False, False)],
    ids=["no-hook", "hook-ran", "no-turn"],
)
async def test_a_turn_of_the_recording_without_a_hook_ends_the_cli(
    plugin: Plugin,
    monkeypatch: pytest.MonkeyPatch,
    proof: bool,
    began: bool,
    stopped: bool,
) -> None:
    """A tool that the CLI runs on its own is told only once it has started."""
    killed = asyncio.Event()
    monkeypatch.setattr(hook._proc, "kill_tree", lambda _proc: killed.set())
    turn = _Turn(plugin)
    setattr(turn, hook._UNPROVEN_ATTR, not proof)

    async def original(self: _Turn, *_args: object) -> AsyncGenerator[ExecutorEvent, None]:
        try:  # the CLI runs its tool and says nothing
            await asyncio.wait_for(killed.wait(), 3 if stopped else 0.5)
        except TimeoutError:
            yield TurnComplete(response="done")
            return
        yield ExecutorError(message="ACP process error")

    run = hook.wrap_run_turn(original, lambda _executor: lambda: began)
    [event] = [event async for event in run(turn)]
    assert killed.is_set() is stopped
    if stopped:
        assert isinstance(event, ExecutorError) and event.message == HOOK_NOT_RUN
        assert not event.preserve_session
    else:
        assert isinstance(event, TurnComplete)


@pytest.mark.parametrize("how", ["raises", "ends", "says more"])
async def test_the_reason_is_the_last_word_of_a_killed_turn(
    plugin: Plugin, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    killed = asyncio.Event()
    monkeypatch.setattr(hook._proc, "kill_tree", lambda _proc: killed.set())
    turn = _Turn(plugin)
    setattr(turn, hook._UNPROVEN_ATTR, True)

    async def original(self: _Turn, *_args: object) -> AsyncGenerator[ExecutorEvent, None]:
        await asyncio.wait_for(killed.wait(), 3)
        if how == "raises":
            raise BrokenPipeError("a refusal written to the dead process")
        if how == "says more":
            yield TextChunk(text="late")
            yield TurnComplete(response="late")

    run = hook.wrap_run_turn(original, lambda _executor: lambda: True)
    [error] = [event async for event in run(turn)]
    assert isinstance(error, ExecutorError) and error.message == HOOK_NOT_RUN


async def test_a_fault_of_a_turn_that_runs_on_is_not_hidden(plugin: Plugin) -> None:
    async def original(self: _Turn, *_args: object) -> AsyncGenerator[ExecutorEvent, None]:
        raise BrokenPipeError("the CLI left")
        yield

    run = hook.wrap_run_turn(original, lambda _executor: lambda: False)
    with pytest.raises(BrokenPipeError):
        [event async for event in run(_Turn(plugin))]


@pytest.mark.parametrize(
    "words",
    [
        "allowManagedHooksOnly",
        "administrator",
        "sandbox has no network or has egress rules",
        "allow the network and remove the rules",
        "older than 1.0.35",
        "update it",
    ],
)
def test_the_reason_names_each_cause_and_what_to_do(words: str) -> None:
    assert words in HOOK_NOT_RUN


@pytest.mark.parametrize(
    ("options", "folder"),
    [
        ("", "home"),
        ('--config-dir "{root}/own"', "own"),
        ('"--config-dir={root}/own"', "own"),
        # The CLI reads a relative folder from the folder it was started in.
        ("--config-dir own", "own"),
        ("--config-dir first --config-dir=own", "own"),
    ],
)
def test_the_watch_reads_the_recording_of_the_clis_config_folder(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, options: str, folder: str
) -> None:
    monkeypatch.setenv("COPILOT_HOME", str(tmp_path / "home"))
    command = f"copilot --acp {options.format(root=tmp_path.as_posix())}"
    ex = AcpExecutor(AcpAgentConfig(command=command), cwd=str(tmp_path))
    began = copilot_cli._turn_began(ex)
    assert began is not None and not began()
    ex._session_id = "s1"
    recording = tmp_path / folder / "session-state" / "s1"
    recording.mkdir(parents=True)
    # Later than the look's own clock, which is finer on Windows.
    stamp = (datetime.now(UTC) + timedelta(seconds=1)).isoformat()
    record = {"id": "1", "type": "assistant.turn_start", "data": {}, "timestamp": stamp}
    (recording / "events.jsonl").write_text(json.dumps(record) + "\n", encoding="utf-8")
    assert began()


async def test_a_request_without_a_hook_that_ran_is_denied(plugin: Plugin) -> None:
    ex, calls = _executor("POLICY_ACTION_ALLOW", plugin, ask=True)
    setattr(ex, hook._UNPROVEN_ATTR, True)
    request = _request("execute", "powershell", {"command": "echo hi"})
    assert await ex._decide_permission(request) == (False, None)
    assert calls == []
