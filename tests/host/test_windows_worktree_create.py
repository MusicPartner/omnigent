"""Worktree creation on Windows: long paths, quiet add, and branch cleanup on failure."""

from __future__ import annotations

import subprocess
from types import SimpleNamespace
from typing import Any

import pytest

from omnigent import windows_text_encoding
from omnigent._fork import windows_text_encoding as windows_text_encoding_topic
from omnigent.host import windows_worktree_create as create


class _WorktreeError(Exception):
    pass


class _FakeGit:
    """Records ``_exec_git`` calls and answers branch lookups from ``branches``."""

    def __init__(self, branches: set[str]) -> None:
        self.branches = branches
        self.calls: list[list[str]] = []

    def run_git(self, args: list[str], *, cwd: str, timeout: float | None = None) -> Any:
        self.calls.append(args)
        if args[:2] == ["branch", "-D"]:
            self.branches.discard(args[-1])
        return subprocess.CompletedProcess(args, 0, "", "")


def _module(git: _FakeGit) -> SimpleNamespace:
    return SimpleNamespace(
        WorktreeError=_WorktreeError,
        _main_work_tree=lambda path: "/repo",
        _local_branch_exists=lambda root, name: name in git.branches,
        _run_git=git.run_git,
    )


def _failing_create(git: _FakeGit, message: str, *, makes_branch: bool = True):
    def create_worktree(**kwargs: Any) -> None:
        if makes_branch:
            git.branches.add(kwargs["branch_name"])
        raise _WorktreeError(message)

    return create_worktree


_CREATE_ARGS = {"repo_path": "/repo", "branch_name": "topic", "existing_branch": False}


@pytest.mark.parametrize(
    "args,expected",
    [
        (
            ["worktree", "add", "-b", "topic", "wt"],
            ["-c", "core.longpaths=true", "worktree", "add", "--quiet", "-b", "topic", "wt"],
        ),
        (
            ["checkout", "--force", "-B", "topic", "abc"],
            ["-c", "core.longpaths=true", "checkout", "--force", "-B", "topic", "abc"],
        ),
        (["fetch", "origin"], ["fetch", "origin"]),
        (["worktree", "list"], ["worktree", "list"]),
    ],
)
def test_windows_adds_long_paths_and_quiet(
    monkeypatch: pytest.MonkeyPatch, args: list[str], expected: list[str]
) -> None:
    monkeypatch.setattr(create, "IS_WINDOWS", True)
    assert create.checkout_args(args) == expected


def test_other_platforms_keep_git_arguments(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(create, "IS_WINDOWS", False)
    args = ["worktree", "add", "-b", "topic", "wt"]
    assert create.checkout_args(args) == args


def test_git_runner_patch_rewrites_worktree_add(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(create, "IS_WINDOWS", True)
    seen: list[tuple[list[str], dict[str, str] | None]] = []
    monkeypatch.setattr(
        windows_text_encoding,
        "git_text_run",
        lambda args, cwd, timeout, env: seen.append((args, env)),
    )
    windows_text_encoding_topic._exec_git(None, None)(
        ["worktree", "add", "wt"], cwd="/repo", timeout=1.0, extra_env={"GIT_X": "1"}
    )
    assert seen == [
        (["-c", "core.longpaths=true", "worktree", "add", "--quiet", "wt"], {"GIT_X": "1"})
    ]


def test_failed_create_deletes_the_branch_it_made() -> None:
    git = _FakeGit(set())
    wrapped = create.wrap_create_worktree(
        _failing_create(git, "git worktree add failed (exit 128)"), _module(git)
    )
    with pytest.raises(_WorktreeError):
        wrapped(**_CREATE_ARGS)
    assert git.branches == set()
    assert ["branch", "-D", "--", "topic"] in git.calls


def test_failed_create_keeps_a_branch_that_existed_before() -> None:
    git = _FakeGit({"topic"})
    wrapped = create.wrap_create_worktree(
        _failing_create(git, "git worktree add failed (exit 128)", makes_branch=False),
        _module(git),
    )
    with pytest.raises(_WorktreeError):
        wrapped(**_CREATE_ARGS)
    assert git.branches == {"topic"}
    assert git.calls == []


def test_failed_create_keeps_a_branch_another_request_created() -> None:
    git = _FakeGit(set())
    wrapped = create.wrap_create_worktree(
        _failing_create(git, "a branch named 'topic' already exists"), _module(git)
    )
    with pytest.raises(_WorktreeError):
        wrapped(**_CREATE_ARGS)
    assert git.branches == {"topic"}


def test_existing_branch_create_is_never_cleaned_up() -> None:
    git = _FakeGit({"topic"})
    wrapped = create.wrap_create_worktree(
        _failing_create(git, "boom", makes_branch=False), _module(git)
    )
    with pytest.raises(_WorktreeError):
        wrapped(**{**_CREATE_ARGS, "existing_branch": True})
    assert git.branches == {"topic"} and git.calls == []


def test_successful_create_is_returned_untouched() -> None:
    git = _FakeGit(set())
    wrapped = create.wrap_create_worktree(lambda **kwargs: "created", _module(git))
    assert wrapped(**_CREATE_ARGS) == "created"
    assert git.calls == []


def test_cleanup_failure_does_not_mask_the_create_error() -> None:
    git = _FakeGit(set())
    module = _module(git)

    def out_of_budget(args: list[str], *, cwd: str, timeout: float | None = None) -> Any:
        raise _WorktreeError("worktree creation timed out")

    module._run_git = out_of_budget
    wrapped = create.wrap_create_worktree(_failing_create(git, "add failed"), module)
    with pytest.raises(_WorktreeError, match="add failed"):
        wrapped(**_CREATE_ARGS)
