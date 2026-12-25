"""A repository that switches off Copilot's hooks gets no session that relies on them."""

from __future__ import annotations

import re
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace

import pytest

from omnigent._fork import patches
from omnigent.inner import acp_copilot_policy_hook as hook
from omnigent.inner.acp_executor import AcpAgentConfig, AcpExecutor
from omnigent.inner.copilot_hook_switch import hook_switch_file
from omnigent.inner.executor import ExecutorError, ExecutorEvent, TurnComplete
from tests.host.test_git_worktree import _git
from tests.host.test_git_worktree import git_repo as git_repo

patches.install()

_ON = '{"disableAllHooks": true}'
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
        # What cannot be parsed is not taken for harmless.
        ('{"disableAllHooks": false', True),
        pytest.param("[" * 100_000, True, id="nested too deeply"),
    ],
)
def test_only_a_json_true_or_an_unparsable_file_counts(
    tmp_path: Path, text: str | bytes, counts: bool
) -> None:
    path = _write(tmp_path, text=text)
    assert hook_switch_file(tmp_path) == (path if counts else None)


def test_an_unreadable_file_counts(tmp_path: Path) -> None:
    path = tmp_path / _FILES[0]
    path.mkdir(parents=True)
    assert hook_switch_file(tmp_path) == path


@pytest.mark.parametrize(
    ("command", "setting", "mode", "advice"),
    [
        ("copilot --acp", True, None, "turn off the server setting"),
        ("copilot --acp", False, "assisted", "use Manual permissions"),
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
) -> None:
    home, workspace = tmp_path / "home", tmp_path / "workspace"
    monkeypatch.setenv("COPILOT_HOME", str(home))
    monkeypatch.setenv("OMNIGENT_FEATURES", "acp_policy_all_tools" if setting else "")
    path = _write(workspace)
    settings = {} if mode is None else {"permission_mode": mode}
    executor = AcpExecutor(AcpAgentConfig(command=command, **settings), cwd=str(workspace))
    executor._policy_evaluator = lambda *_: None  # type: ignore[assignment,return-value]
    executor._copilot_gate = SimpleNamespace(environment=dict)
    if advice is None:
        assert hook.ASK_ALL_ENV not in executor._build_spawn_env()
        return
    with pytest.raises(hook.HookUnavailableError, match=re.escape(str(path))) as refused:
        executor._build_spawn_env()
    assert advice in str(refused.value)
    path.unlink()
    assert executor._build_spawn_env()[hook.ASK_ALL_ENV] == "1"
    assert not home.exists()
    hook.drop_plugin(executor)


@pytest.mark.parametrize("relies", [True, False])
async def test_a_file_that_appears_between_two_turns_refuses_the_second(
    tmp_path: Path, relies: bool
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

    path = _write(tmp_path)
    second = [event async for event in run_turn(executor)]
    hook.drop_plugin(executor)
    if not relies:
        assert second == done
        return
    [error] = second
    assert isinstance(error, ExecutorError) and str(path) in error.message
    # A session started while the file was there has no hooks, so its process must go.
    assert not error.preserve_session
