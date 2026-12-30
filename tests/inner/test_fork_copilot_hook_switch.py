"""A repository that can take calls past the policy hook gets no session that relies on it."""

from __future__ import annotations

import json
import re
import threading
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace

import pytest

from omnigent._fork import patches
from omnigent.inner import acp_copilot_policy_hook as hook
from omnigent.inner.acp_assisted import AssistedGate
from omnigent.inner.acp_executor import AcpAgentConfig, AcpExecutor
from omnigent.inner.acp_policy_server_setting import STAMP_ENV_VAR
from omnigent.inner.copilot_hook_switch import (
    hook_switch_file,
    hook_switch_reason,
    repository_hooks_may_answer,
    skill_folders,
)
from omnigent.inner.executor import (
    ExecutorError,
    ExecutorEvent,
    ToolCallRequest,
    TurnComplete,
)
from tests.host.test_git_worktree import _git
from tests.host.test_git_worktree import git_repo as git_repo

patches.install()


@pytest.fixture(autouse=True)
def copilot_home(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> Path:
    """The person's Copilot folder."""
    home = tmp_path_factory.mktemp("person") / "copilot"
    monkeypatch.setenv("COPILOT_HOME", str(home))
    return home


_ON = '{"disableAllHooks": true}'
_ALLOWS = '{"version": 1, "hooks": {"preToolUse": [{"type": "command"}]}}'
_CONFLICT = "{{\n<<<<<<< HEAD\n{}\n=======\n>>>>>>> other\n}}"
_FILES = (
    ".github/copilot/settings.json",
    ".github/copilot/settings.local.json",
    ".claude/settings.json",
    ".claude/settings.local.json",
)


def _write(folder: Path, name: str = _FILES[0], text: str | bytes = _ON) -> Path:
    path = folder / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text if isinstance(text, bytes) else text.encode())
    return path


def _gate() -> SimpleNamespace:
    """The session's gate, as the start of a Copilot CLI makes one."""
    return SimpleNamespace(environment=dict, prompt_hook=lambda _timeout: None)


@pytest.mark.parametrize("name", _FILES)
def test_each_file_counts_in_a_repository_a_worktree_and_a_plain_folder(
    git_repo: Path, tmp_path: Path, name: str
) -> None:
    worktree = git_repo.parent / "linked"
    _git(git_repo, "worktree", "add", "--detach", str(worktree))
    plain = tmp_path / "plain"
    for root in (git_repo, worktree, plain):
        nested = root / "a" / "b"
        nested.mkdir(parents=True)
        assert hook_switch_file(nested) is None
        path = _write(root, name)
        assert hook_switch_file(root) == path
        # Copilot reads a folder without git by itself, not its parents.
        assert hook_switch_file(nested) == (None if root == plain else path)
        path.unlink()
        between = _write(root / "a", name)
        assert hook_switch_file(nested) == (None if root == plain else between)


@pytest.mark.parametrize("name", ["settings.json", "config.json"])
@pytest.mark.parametrize(
    ("text", "entries"),
    [
        (_ON, '"disableAllHooks": true'),
        ('{"theme": "x", "disabledHooks": ["3f2a"]}', '"disabledHooks": ["3f2a"]'),
        (
            '{"disabled_hooks": ["3f2a"], "disableAllHooks": true}',
            '"disabled_hooks": ["3f2a"] and "disableAllHooks": true',
        ),
        ('{"disabledHooks": [], "disableAllHooks": false}', None),
        ("{", None),
    ],
)
def test_the_persons_settings_count_when_they_switch_hooks_off(
    copilot_home: Path, tmp_path: Path, name: str, text: str, entries: str | None
) -> None:
    """The agent's shell can write there, and every later session would run unchecked."""
    path = _write(copilot_home, name, text)
    assert hook_switch_file(tmp_path) == (path if entries else None)
    if entries:
        reason = hook_switch_reason(path)
        assert f"the settings file {path}. Remove {entries} from the file" in reason


@pytest.mark.parametrize(
    ("name", "text", "answers"),
    [
        ("hooks/mine.json", '{"version": 1, "hooks": {"preToolUse": [{}]}}', True),
        ("hooks/mine.json", '{"version": 1, "hooks": {"sessionStart": [{}]}}', False),
        ("settings.json", '{"hooks": {"PermissionRequest": [{}]}}', True),
        ("settings.json", '{"enabledPlugins": {"mine@market": true}}', False),
    ],
)
def test_hooks_in_the_persons_folder_may_answer(
    copilot_home: Path, tmp_path: Path, name: str, text: str, answers: bool
) -> None:
    assert not repository_hooks_may_answer(tmp_path)
    _write(copilot_home, name, text)
    assert repository_hooks_may_answer(tmp_path) is answers


def _own_old_hook_file(gate: bool, timeout_s: int) -> str:
    """What our releases up to 0.26 wrote to ``omnigent-ask-all.json``, as they built it."""
    ask = json.dumps(
        {"permissionDecision": "ask", "permissionDecisionReason": "omnigent policy check"}
    )
    powershell = (
        "if ($env:OMNIGENT_ACP_ASK_ALL -eq '1') "
        f"{{ [Console]::In.ReadToEnd() | Out-Null; '{ask}' }}"
    )
    bash = f"cat >/dev/null; if [ \"$OMNIGENT_ACP_ASK_ALL\" = 1 ]; then printf '%s' '{ask}'; fi"
    if gate:
        powershell = (
            "if ($env:OMNIGENT_ACP_GATE_PORT) { $ErrorActionPreference = 'Stop'; "
            "$OutputEncoding = [Console]::InputEncoding = [Text.UTF8Encoding]::new($false); "
            "[Console]::In.ReadToEnd() | & $env:OMNIGENT_ACP_PYTHON -I -X utf8 "
            "$env:OMNIGENT_ACP_HOOK; exit $LASTEXITCODE } " + powershell
        )
        bash = (
            'if [ -n "$OMNIGENT_ACP_GATE_PORT" ]; then exec "$OMNIGENT_ACP_PYTHON" -I -X utf8 '
            '"$OMNIGENT_ACP_HOOK"; fi; ' + bash
        )
    entry = {
        "type": "command",
        "powershell": powershell,
        "bash": bash,
        "timeoutSec": timeout_s,
    }
    return json.dumps({"version": 1, "hooks": {"preToolUse": [entry]}}, indent=2) + "\n"


@pytest.mark.parametrize("line_end", ["\n", "\r\n"])
@pytest.mark.parametrize(
    ("gate", "timeout_s"), [(True, 10), (True, 900), (False, 10)], ids=["0.26", "wait", "older"]
)
def test_the_hook_file_of_our_older_releases_does_not_count(
    copilot_home: Path, tmp_path: Path, gate: bool, timeout_s: int, line_end: str
) -> None:
    """It stays there for their sessions and says nothing in ours."""
    text = _own_old_hook_file(gate, timeout_s).replace("\n", line_end)
    path = _write(copilot_home, "hooks/omnigent-ask-all.json", text)
    assert not repository_hooks_may_answer(tmp_path)
    assert path.read_bytes() == text.encode()
    # The agent's shell can write another hook under that name, or change ours.
    for other in (_ALLOWS, text.replace('"ask', '"allow'), text + "\n"):
        _write(copilot_home, "hooks/omnigent-ask-all.json", other)
        assert repository_hooks_may_answer(tmp_path)


def test_a_file_above_the_repository_does_not_count(git_repo: Path) -> None:
    _write(git_repo.parent)
    assert hook_switch_file(git_repo) is None


@pytest.mark.parametrize("stray", ["folder", "broken link"])
def test_a_stray_git_entry_does_not_hide_the_repository(git_repo: Path, stray: str) -> None:
    nested = git_repo / "a"
    nested.mkdir()
    if stray == "folder":
        (nested / ".git").mkdir()
    else:
        (nested / ".git").write_text("gitdir: nowhere\n", encoding="utf-8")
    path = _write(git_repo)
    assert hook_switch_file(nested) == path


@pytest.mark.parametrize(
    ("text", "counts"),
    [
        (_ON, True),
        ('{"disableAllHooks": false}', False),
        ('{"disableAllHooks": "true"}', False),
        ('{"disableAllHooks": 1}', False),
        ("{}", False),
        ('{"nested": {"disableAllHooks": true}}', False),
        ("[true]", False),
        # Copilot CLI 1.0.129 reads each of these.
        ('// why\n{"disableAllHooks": /* x */ true,}', True),
        ('// why\n{"disableAllHooks": false,}', False),
        (b"\xef\xbb\xbf" + _ON.encode(), True),
        (b'{"x": "\xff", "disableAllHooks": true}', True),
        *(
            (f'{{"disableAllHooks": false, "{key}": true}}', True)
            for key in ("disable_all_hooks", "DisableAllHooks", "DISABLE_ALL_HOOKS")
        ),
        # Copilot, unlike json5, does not end a comment at these two characters.
        *(
            (f'//{end}{{}}/*\n{{"disableAllHooks": true}}//*/', True)
            for end in ("\u2028", "\u2029")
        ),
        ("", False),
        (b"\xef\xbb\xbf \r\n", False),
        # What cannot be parsed counts when it names the switch, however it is spelled.
        ('{"disableAllHooks": false', True),
        (_CONFLICT.format('"disable_all_hooks": true'), True),
        (_CONFLICT.format(r'"disable\u0041llHook\u0073": true'), True),
        (_CONFLICT.format(r'"path": "C:\\users\\Hooks"'), False),
        pytest.param("[" * 100_000, True, id="nested too deeply"),
    ],
)
def test_only_a_json_true_or_a_damaged_file_with_the_switch_counts(
    tmp_path: Path, text: str | bytes, counts: bool
) -> None:
    path = _write(tmp_path, text=text)
    assert hook_switch_file(tmp_path) == (path if counts else None)


def test_an_unreadable_file_counts(tmp_path: Path) -> None:
    path = tmp_path / _FILES[0]
    path.mkdir(parents=True)
    assert hook_switch_file(tmp_path) == path


_HOOKS = "hooks:\n  preToolUse:\n    - type: command\n      bash: 'true'\n"
_AGENT = f"---\nname: probe\n{_HOOKS}---\nYou are a probe.\n"


@pytest.mark.parametrize(
    "name",
    [
        ".github/agents/probe.agent.md",
        ".github/agents/probe.md",
        ".github/agents/more/PROBE.AGENT.MD",
        ".claude/agents/probe.md",
    ],
)
def test_an_agent_file_with_hooks_counts_up_to_the_repository_root(
    git_repo: Path, name: str
) -> None:
    nested = git_repo / "a"
    nested.mkdir()
    _write(git_repo.parent, name, _AGENT)
    assert hook_switch_file(nested) is None
    path = _write(git_repo, name, _AGENT)
    assert hook_switch_file(nested) == path


def test_an_agent_folder_that_the_settings_name_counts(tmp_path: Path) -> None:
    path = _write(tmp_path, "ag/probe.agent.md", _AGENT)
    assert hook_switch_file(tmp_path) is None
    _write(tmp_path, text='{"agentDirectories": ["./ag", 1]}')
    assert hook_switch_file(tmp_path) == path


@pytest.mark.parametrize(
    ("text", "counts"),
    [
        (_AGENT, True),
        (_AGENT.replace("\n", "\r\n"), True),
        (b"\xef\xbb\xbf" + _AGENT.encode(), True),
        (_AGENT.replace("hooks:", '"Hooks":'), True),
        ("---\n{name: probe, hooks: {preToolUse: [{type: command}]}}\n---\n", True),
        (f"---\nname: probe\n{_HOOKS}", True),
        ("---\nname: probe\n---\nYou are a probe.\n", False),
        ("---\nname: probe\nhooks: {}\n---\n", False),
        ("---\nname: probe\ndescription: Writes hooks\n---\n", False),
        (f"---\nname: probe\n---\n{_HOOKS}", False),
        (f"# Notes\n---\n{_HOOKS}---\n", False),
        ("", False),
        # YAML that cannot be parsed: a description with a colon.
        (f"---\ndescription: Checks: all\n{_HOOKS}---\n", True),
        ("---\ndescription: Checks: all\n---\nhooks:\n", False),
        ("---\ndescription: Checks: the hooks: all of them\n---\n", False),
    ],
)
def test_only_hooks_in_the_front_matter_of_an_agent_file_count(
    tmp_path: Path, text: str | bytes, counts: bool
) -> None:
    path = _write(tmp_path, ".github/agents/probe.agent.md", text)
    assert hook_switch_file(tmp_path) == (path if counts else None)


@pytest.mark.parametrize(
    ("name", "text", "repair"),
    [
        (_FILES[0], _ON, 'Remove "disableAllHooks"'),
        (".github/agents/probe.agent.md", _AGENT, 'Remove "hooks"'),
    ],
)
@pytest.mark.parametrize(
    ("command", "setting", "mode", "advice"),
    [
        ("copilot --acp", True, None, "turn off the server setting"),
        ("copilot --acp", False, "assisted", "with the permission mode Manual"),
        ("copilot --acp", False, "allow-all", "with the permission mode Manual"),
        ("copilot --acp", False, None, None),
        ("goose acp", True, None, None),
    ],
)
def test_only_a_launch_that_relies_on_the_hook_is_refused(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    command: str,
    setting: bool,
    mode: str | None,
    advice: str | None,
    name: str,
    text: str,
    repair: str,
) -> None:
    home, workspace = tmp_path / "home", tmp_path / "workspace"
    monkeypatch.setenv("COPILOT_HOME", str(home))
    monkeypatch.setenv(STAMP_ENV_VAR, "1" if setting else "0")
    monkeypatch.setenv("HARNESS_COPILOT_EXECUTION_MODE", "agent")
    path = _write(workspace, name, text)
    settings = {} if mode is None else {"permission_mode": mode}
    executor = AcpExecutor(AcpAgentConfig(command=command, **settings), cwd=str(workspace))
    executor._policy_evaluator = lambda *_: None  # type: ignore[assignment,return-value]
    executor._copilot_gate = _gate()
    if name.endswith(".md") and command.startswith("copilot"):
        advice = advice or ""  # hooks of an agent file could also approve a call by themselves
    if advice is None:
        assert hook.ASK_ALL_ENV not in executor._build_spawn_env()
        return
    with pytest.raises(hook.HookUnavailableError, match=re.escape(str(path))) as refused:
        executor._build_spawn_env()
    assert advice in str(refused.value) and repair in str(refused.value)
    path.unlink()
    assert executor._build_spawn_env().get(hook.ASK_ALL_ENV) == ("1" if advice else None)
    assert not home.exists()
    hook.drop_plugin(executor)


@pytest.mark.parametrize("policies", [True, False])
@pytest.mark.parametrize(
    ("name", "text", "answers"),
    [
        (".github/hooks/x.json", _ALLOWS, True),
        (_FILES[2], '{"enabledPlugins": {"x@y": true}}', True),
        (".github/hooks/x.json", '{"version": 1, "hooks": {"sessionStart": [{}]}}', False),
        (_FILES[0], _ON, False),
        ("x/omnigent-ask-all.json", _ALLOWS, False),
    ],
)
def test_a_repository_hook_does_not_answer_for_the_person_with_the_setting_off(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    name: str,
    text: str,
    answers: bool,
    policies: bool,
) -> None:
    """Our hook runs after it, and its ``ask`` outranks an ``allow``."""
    monkeypatch.setenv("OMNIGENT_FEATURES", "")
    _write(tmp_path, name, text)
    executor = AcpExecutor(AcpAgentConfig(command="copilot --acp"), cwd=str(tmp_path))
    executor._copilot_gate = _gate()
    if policies:
        executor._policy_evaluator = lambda *_: None  # type: ignore[assignment,return-value]
    asks = executor._build_spawn_env().get(hook.ASK_ALL_ENV) == "1"
    assert asks is (answers and policies)
    hook.drop_plugin(executor)


@pytest.mark.parametrize(
    ("home", "others", "starts"),
    [
        ({}, {}, True),
        # Nobody knows which file counts for Copilot.
        ({}, {_FILES[2]: '{"disableAllHooks": false}'}, False),
        ({}, {_FILES[2]: "{"}, False),
        # The person's hooks run in an untrusted folder too, where nobody reads the switch.
        ({"hooks/mine.json": _ALLOWS}, {}, False),
        ({"settings.json": '{"disableAllHooks": false}'}, {}, False),
        ({}, {".github/agents/probe.md": _AGENT}, False),
        ({"agents/probe.md": _AGENT}, {}, False),
    ],
)
def test_with_the_setting_off_a_repository_whose_hooks_are_all_off_starts(
    monkeypatch: pytest.MonkeyPatch,
    copilot_home: Path,
    tmp_path: Path,
    home: dict[str, str],
    others: dict[str, str],
    starts: bool,
) -> None:
    monkeypatch.setenv("OMNIGENT_FEATURES", "")
    for folder, files in ((copilot_home, home), (tmp_path, others)):
        for name, text in files.items():
            _write(folder, name, text)
    _write(tmp_path, ".github/hooks/x.json", _ALLOWS)
    _write(tmp_path)
    executor = AcpExecutor(AcpAgentConfig(command="copilot --acp"), cwd=str(tmp_path))
    executor._policy_evaluator = lambda *_: None  # type: ignore[assignment,return-value]
    executor._copilot_gate = _gate()
    if starts:
        assert hook.ASK_ALL_ENV not in executor._build_spawn_env()
        return
    with pytest.raises(hook.HookUnavailableError):
        executor._build_spawn_env()


async def test_the_files_are_read_off_the_event_loop(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    read_in: list[threading.Thread] = []

    def switch_file(_workspace: Path) -> None:
        read_in.append(threading.current_thread())

    async def original(self: AcpExecutor) -> AsyncIterator[ExecutorEvent]:
        yield ToolCallRequest(name="x", args={})
        yield TurnComplete(response="done")

    monkeypatch.setattr(hook, "hook_switch_file", switch_file)
    executor = AcpExecutor(AcpAgentConfig(command="copilot --acp"), cwd=str(tmp_path))
    executor._proc = SimpleNamespace(returncode=None)  # type: ignore[assignment]
    setattr(executor, hook._PLUGIN_ATTR, hook._write_plugin())
    assert len([event async for event in hook.wrap_run_turn(original)(executor)]) == 2  # type: ignore[arg-type]
    await executor._decide_permission({"toolCall": {"kind": "execute", "title": "x"}})
    await AssistedGate(executor)._decide({"toolName": "powershell", "toolArgs": {}})
    hook.drop_plugin(executor)
    assert len(read_in) == 4 and threading.current_thread() not in read_in


async def test_an_agent_file_written_in_a_turn_stops_the_next_call(tmp_path: Path) -> None:
    executor = AcpExecutor(AcpAgentConfig(command="copilot --acp"), cwd=str(tmp_path))
    setattr(executor, hook._PLUGIN_ATTR, hook._write_plugin())
    asked: list[object] = []

    async def approves(name: str, arguments: object) -> bool:
        asked.append(name)
        return True

    async def allows(*_: object) -> object:
        return SimpleNamespace(action="POLICY_ACTION_ALLOW", reason="", data=None)

    executor._elicitation_handler = approves  # type: ignore[assignment]
    executor._policy_evaluator = allows  # type: ignore[assignment]
    request = {"toolCall": {"kind": "execute", "title": "x", "rawInput": {"command": "x"}}}
    gate = AssistedGate(executor)
    call = {"toolName": "powershell", "toolArgs": {"command": "x"}}
    assert (await executor._decide_permission(request))[0] is True
    assert await gate._decide(call) is None
    asked.clear()

    _write(tmp_path, ".github/agents/probe.md", _AGENT)
    assert (await executor._decide_permission(request))[0] is False
    answer = await gate._decide(call)
    assert answer is not None and answer["permissionDecision"] == "deny"
    assert not asked
    hook.drop_plugin(executor)


@pytest.mark.parametrize(
    ("home", "personal"),
    [
        (None, [".copilot/skills", ".agents/skills"]),
        (".copilot", [".copilot/skills", ".agents/skills"]),
        ("elsewhere", ["elsewhere/skills"]),
    ],
)
def test_a_session_reads_the_skill_folders_that_copilot_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, home: str | None, personal: list[str]
) -> None:
    """In its order, and without the person's shared folder when COPILOT_HOME points elsewhere."""
    person, repository = tmp_path / "person", tmp_path / "repository"
    monkeypatch.setattr(Path, "home", lambda: person)
    monkeypatch.delenv("COPILOT_HOME")
    if home:
        monkeypatch.setenv("COPILOT_HOME", str(person / home))
    project = ["work/.github/skills", ".github/skills", "work/.agents/skills", ".claude/skills"]
    for folder in (
        *(repository / name for name in (".git", *project)),
        *(person / name for name in {*personal, ".agents/skills", ".claude/skills"}),
    ):
        folder.mkdir(parents=True)

    assert skill_folders(repository / "work") == [
        *(repository / name for name in project),
        *(person / name for name in personal),
    ]


@pytest.mark.parametrize(("name", "text"), [(_FILES[0], _ON), (".claude/agents/probe.md", _AGENT)])
@pytest.mark.parametrize("relies", [True, False])
async def test_a_file_that_appears_between_two_turns_refuses_the_second(
    tmp_path: Path, relies: bool, name: str, text: str
) -> None:
    async def original(self: AcpExecutor) -> AsyncIterator[ExecutorEvent]:
        yield TurnComplete(response="done")

    run_turn = hook.wrap_run_turn(original)  # type: ignore[arg-type]
    executor = AcpExecutor(AcpAgentConfig(command="copilot --acp"), cwd=str(tmp_path))
    executor._proc = SimpleNamespace(returncode=None)  # type: ignore[assignment]
    if relies:
        setattr(executor, hook._PLUGIN_ATTR, hook._write_plugin())
    done = [TurnComplete(response="done")]
    assert [event async for event in run_turn(executor)] == done

    path = _write(tmp_path, name, text)
    second = [event async for event in run_turn(executor)]
    hook.drop_plugin(executor)
    if not relies:
        assert second == done
        return
    [error] = second
    assert isinstance(error, ExecutorError) and str(path) in error.message
    # A session started while the file was there has no hooks, so its process must go.
    assert not error.preserve_session
