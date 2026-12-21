"""The public repository carries no fork documentation (it lives in the private docs repo).

Every tracked markdown file must exist in upstream (``dev/fork/upstream-markdown-files.txt``),
be the agent configuration file, or sit under ``tests/``. No git history is needed.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
UPSTREAM_LIST = ROOT / "dev" / "fork" / "upstream-markdown-files.txt"

# Fork-added markdown that is configuration for agents, not documentation.
ALLOWED_FORK_MARKDOWN = {"AGENTS.fork.md"}


def upstream_markdown() -> set[str]:
    lines = UPSTREAM_LIST.read_text(encoding="utf-8").splitlines()
    return {line for line in lines if line and not line.startswith("#")}


def tracked_markdown(root: Path = ROOT) -> list[str]:
    listing = subprocess.run(
        ["git", "ls-files", "-z", "--", "*.md"],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    )
    return sorted(path for path in listing.stdout.split("\0") if path)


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
        f"Remove these markdown files: {added}. If upstream added them in a new release, "
        "regenerate dev/fork/upstream-markdown-files.txt (command in its first line)."
    )


def test_retired_windows_doc_folder_is_absent() -> None:
    assert not (ROOT / "docs" / "windows").exists()


def test_upstream_list_is_sorted_markdown_paths() -> None:
    paths = UPSTREAM_LIST.read_text(encoding="utf-8").splitlines()[1:]
    assert paths == sorted(paths)
    assert all(path.endswith(".md") for path in paths)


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
