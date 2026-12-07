"""Create git worktrees on Windows for repositories with long paths.

``git worktree add`` fails with ``Could not reset index file to revision 'HEAD'`` when a
tracked path exceeds the Windows path limit and the clone lacks ``core.longpaths``, and
the error then embeds git's progress output. A failed create also leaves the branch it
made, so the next attempt with the same name is refused.
"""

from __future__ import annotations

import contextlib
import functools
from collections.abc import Callable
from typing import Any

from omnigent._platform import IS_WINDOWS

_LONG_PATHS = ["-c", "core.longpaths=true"]


def checkout_args(args: list[str]) -> list[str]:
    """Return git argv for a worktree add or checkout that works with long paths.

    :param args: Git argv after ``git``, e.g. ``["worktree", "add", "-b", "topic", "wt"]``.
    :returns: *args* with ``core.longpaths`` enabled and ``--quiet`` on ``worktree add``
        on Windows; anything else, and every other platform, is returned unchanged.
    """
    if not IS_WINDOWS:
        return args
    if args[:2] == ["worktree", "add"]:
        return [*_LONG_PATHS, "worktree", "add", "--quiet", *args[2:]]
    if args[:1] == ["checkout"]:
        return [*_LONG_PATHS, *args]
    return args


def _absent_branch_root(module: Any, repo_path: str, branch_name: str) -> str | None:  # type: ignore[explicit-any]
    """Return the repository root when ``branch_name`` does not exist yet, else ``None``."""
    try:
        repo_root = module._main_work_tree(repo_path)
        return None if module._local_branch_exists(repo_root, branch_name) else repo_root
    except module.WorktreeError:
        return None


def _delete_new_branch(module: Any, repo_root: str, branch_name: str) -> None:  # type: ignore[explicit-any]
    """Drop the branch a failed create left behind within what is left of its budget."""
    with contextlib.suppress(module.WorktreeError):
        module._run_git(["worktree", "prune"], cwd=repo_root)
        module._run_git(["branch", "-D", "--", branch_name], cwd=repo_root)


def wrap_create_worktree(original: Callable[..., Any], module: Any) -> Callable[..., Any]:  # type: ignore[explicit-any]
    """Delete the branch a failed create made, never one that existed before."""

    @functools.wraps(original)
    def wrapped(**kwargs: Any) -> Any:  # type: ignore[explicit-any]
        if kwargs["existing_branch"]:
            return original(**kwargs)
        repo_root = _absent_branch_root(module, kwargs["repo_path"], kwargs["branch_name"])
        try:
            return original(**kwargs)
        except module.WorktreeError as error:
            # "already exists" means another request owns the branch now.
            if repo_root is not None and "already exists" not in str(error):
                _delete_new_branch(module, repo_root, kwargs["branch_name"])
            raise

    return wrapped
