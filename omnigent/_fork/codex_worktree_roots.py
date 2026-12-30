"""Let native Codex commit in a linked worktree, whose Git metadata lies outside its folder."""

from __future__ import annotations

import functools
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from omnigent._fork.patches import Patch, register


def linked_worktree_common_dir(path: Path) -> Path | None:
    """Return the shared Git directory only for a registered linked worktree."""
    from omnigent.runtime import filesystem_registry as git

    root = git.detect_git_root(path)
    if root is None or not (root / ".git").is_file():
        return None
    try:
        entry = root / ".git"
        git_dir = git._resolve_gitfile(entry)
        common = git._git_common_dir(root)
        if git_dir is None or git_dir.parent != common / "worktrees":
            return None
        # A copied .git file alone must not grant access to another repository.
        backlink = git._read_git_marker(git_dir / "gitdir")
        if backlink and (git_dir / backlink).resolve() == entry:
            return common
    except (OSError, ValueError, RuntimeError):
        return None
    return None


def _with_git_metadata(
    original: Callable[..., tuple[Path, list[str]]],
    module: Any,  # noqa: ARG001
) -> Callable[..., tuple[Path, list[str]]]:
    @functools.wraps(original)
    def codex_workspace_roots(args: Sequence[str], cwd: Path) -> tuple[Path, list[str]]:
        effective_cwd, roots = original(args, cwd)
        common = linked_worktree_common_dir(effective_cwd)
        if (
            common is not None
            and not common.is_relative_to(effective_cwd.resolve())
            and str(common) not in roots
        ):
            roots.append(str(common))
        return effective_cwd, roots

    return codex_workspace_roots


register(
    Patch(
        "omnigent.harnesses.codex_native.launch_args",
        "codex_workspace_roots",
        _with_git_metadata,
        "43f7062bd549fbfd",
        "Codex may write the shared Git directory of a registered linked worktree",
    )
)
