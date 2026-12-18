"""Native Codex write access for linked worktrees."""

from pathlib import Path

from omnigent.harnesses.codex_native.launch_args import codex_workspace_roots
from tests.host.test_git_worktree import _git
from tests.host.test_git_worktree import git_repo as git_repo


def test_linked_worktree_roots(git_repo: Path) -> None:
    linked = git_repo.parent / "linked"
    common = git_repo / ".git"
    _git(git_repo, "worktree", "add", "--detach", str(linked))
    nested = linked / "nested"
    nested.mkdir()
    copied = git_repo.parent / "copied"
    copied.mkdir()
    (copied / ".git").write_bytes((linked / ".git").read_bytes())

    for cwd, expected in (
        (git_repo.parent, []),
        (git_repo, []),
        (copied, []),
        (linked, [str(common)]),
        (nested, [str(common)]),
    ):
        assert codex_workspace_roots([], cwd) == (cwd, expected)

    args = ["--cd", str(linked), "--add-dir", str(common)]
    assert codex_workspace_roots(args, git_repo) == (linked, [str(common)])
