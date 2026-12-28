"""The public repository carries no fork documentation (it lives in the private docs repo).

Every tracked markdown file must exist in the upstream release the fork builds on, be named
below, or sit under ``tests/``. Needs that release's commit in the git history.
"""

from __future__ import annotations

import runpy
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
UPSTREAM_RELEASE = runpy.run_path(str(ROOT / ".github/scripts/ci/fork-test-files.py"))[
    "UPSTREAM_RELEASE"
]

ALLOWED_FORK_MARKDOWN = {
    # Configuration for agents, not documentation.
    "AGENTS.fork.md",
    # Came with the picked upstream pull request for the native Copilot harness.
    "docs/COPILOT_NATIVE_DESIGN.md",
}


def _git_paths(*args: str) -> list[str]:
    listing = subprocess.run(
        ["git", *args], cwd=ROOT, check=True, capture_output=True, encoding="utf-8"
    )
    return sorted(path for path in listing.stdout.split("\0") if path)


def upstream_markdown() -> set[str]:
    paths = _git_paths("ls-tree", "-r", "-z", "--name-only", UPSTREAM_RELEASE)
    return {path for path in paths if path.endswith(".md")}


def tracked_markdown() -> list[str]:
    return _git_paths("ls-files", "-z", "--", "*.md")


def fork_documentation(paths: list[str], upstream: set[str]) -> list[str]:
    """Return the markdown paths that upstream does not have and that are not allowed."""
    return [
        path
        for path in paths
        if path not in upstream
        and path not in ALLOWED_FORK_MARKDOWN
        and not path.startswith("tests/")
    ]


def test_repository_has_no_fork_documentation() -> None:
    added = fork_documentation(tracked_markdown(), upstream_markdown())
    assert added == [], (
        "Fork docs belong in the private docs repo, not in this repository. "
        f"Remove these markdown files: {added}."
    )


def test_retired_windows_doc_folder_is_absent() -> None:
    assert not (ROOT / "docs" / "windows").exists()


@pytest.mark.parametrize(
    ("paths", "expected"),
    [
        (["AGENTS.fork.md", "README.md", "tests/fixtures/sample.md"], []),
        (["docs/NOTES.md"], ["docs/NOTES.md"]),
        (["docs/windows/README.md"], ["docs/windows/README.md"]),
        ([".github/FORK_MAINTENANCE.md", "README.md"], [".github/FORK_MAINTENANCE.md"]),
    ],
)
def test_fork_documentation_detection(paths: list[str], expected: list[str]) -> None:
    assert fork_documentation(paths, {"README.md"}) == expected
