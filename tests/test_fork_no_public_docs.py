"""The public repository carries no fork documentation (it lives in the private docs repo).

Upstream's own markdown stays. The check needs no git history: it rejects the retired
fork doc folder and any tracked markdown that is named or placed like fork or Windows
documentation, apart from the agent configuration file.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

# Fork-added markdown that is configuration for agents, not documentation.
ALLOWED_FORK_MARKDOWN = {"AGENTS.fork.md"}
# Upstream markdown whose name happens to contain "fork".
UPSTREAM_FORK_NAMED_MARKDOWN = {
    "docs/superpowers/plans/2026-09-07-fork-discoverability.md",
    "docs/superpowers/specs/2026-09-07-fork-discoverability-design.md",
}
# Directories that hold only fork-owned code, where no markdown belongs.
FORK_OWNED_DIRECTORIES = ("omnigent/_fork/", "dev/fork/", "docs/windows/")
FORK_NAME_MARKERS = ("fork", "windows", "patches-by-module")


def tracked_markdown(root: Path = ROOT) -> list[str]:
    listing = subprocess.run(
        ["git", "ls-files", "-z", "--", "*.md"],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    )
    return sorted(path for path in listing.stdout.split("\0") if path)


def fork_documentation(paths: list[str]) -> list[str]:
    """Return the paths that look like fork documentation."""
    return [
        path
        for path in paths
        if path not in ALLOWED_FORK_MARKDOWN
        and not path.startswith("tests/")
        and (
            path.startswith(FORK_OWNED_DIRECTORIES)
            or (
                path not in UPSTREAM_FORK_NAMED_MARKDOWN
                and any(marker in path.lower() for marker in FORK_NAME_MARKERS)
            )
        )
    ]


def test_repository_has_no_fork_documentation() -> None:
    assert fork_documentation(tracked_markdown()) == []


def test_retired_windows_doc_folder_is_absent() -> None:
    assert not (ROOT / "docs" / "windows").exists()


@pytest.mark.parametrize(
    ("paths", "expected"),
    [
        (["AGENTS.fork.md", "README.md", "docs/CONFIG.md"], []),
        (["docs/windows/README.md"], ["docs/windows/README.md"]),
        (["dev/fork/NOTES.md"], ["dev/fork/NOTES.md"]),
        (["omnigent/_fork/NOTES.md"], ["omnigent/_fork/NOTES.md"]),
        ([".github/FORK_MAINTENANCE.md"], [".github/FORK_MAINTENANCE.md"]),
        (["docs/Windows-notes.md"], ["docs/Windows-notes.md"]),
        (["tests/fixtures/windows/sample.md"], []),
        (sorted(UPSTREAM_FORK_NAMED_MARKDOWN), []),
    ],
)
def test_fork_documentation_detection(paths: list[str], expected: list[str]) -> None:
    assert fork_documentation(paths) == expected
