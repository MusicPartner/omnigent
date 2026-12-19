"""Checkout preparation with shared Git configuration."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from dev import prepare_checkout


@pytest.mark.parametrize("edit", [None, "unstaged", "staged", "untracked"])
def test_prepare_second_worktree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, edit: str | None
) -> None:
    def git(root: Path, *args: str) -> str:
        return subprocess.check_output(["git", *args], cwd=root, text=True).strip()

    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init")
    git(repo, "config", "core.autocrlf", "true")
    (repo / ".gitattributes").write_bytes(b"explicit.txt text eol=crlf\n")
    (repo / "explicit.txt").write_bytes(b"original\n")
    (repo / "line endings.txt").write_bytes(b"original\n")
    (repo / "edit.txt").write_bytes(b"original\n")
    git(repo, "add", ".")
    git(
        repo,
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.com",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-m",
        "Initial commit",
    )
    first = tmp_path / "first"
    second = tmp_path / "second"
    for checkout in (first, second):
        git(repo, "worktree", "add", "--detach", str(checkout))
        assert (checkout / "line endings.txt").read_bytes() == b"original\r\n"

    monkeypatch.setattr(prepare_checkout, "ROOT", first)
    prepare_checkout._configure_windows_git([])
    assert git(second, "config", "core.autocrlf") == "false"
    monkeypatch.setattr(prepare_checkout, "ROOT", second)
    edited = second / ("new.txt" if edit == "untracked" else "edit.txt")
    if edit:
        edited.write_bytes(b"modified\r\n")
    if edit == "staged":
        git(second, "add", edited.name)
    index_before = git(second, "ls-files", "--stage")

    prepare_checkout._configure_windows_git([])

    assert git(second, "ls-files", "--stage") == index_before
    lines = second / "line endings.txt"
    if edit:
        assert edited.read_bytes() == b"modified\r\n"
        assert lines.read_bytes() == b"original\r\n"
        if edit == "untracked":
            edited.unlink()
            # A newer index lets Git trust the cached file stats without reading content.
            index = second / git(second, "rev-parse", "--git-path", "index")
            timestamp = index.stat().st_mtime + 2
            os.utime(index, (timestamp, timestamp))
        else:
            if edit == "staged":
                git(second, "restore", "--staged", edited.name)
            edited.write_bytes(b"original\r\n")
        prepare_checkout._configure_windows_git([])
    assert lines.read_bytes() == b"original\n"
    assert (second / "explicit.txt").read_bytes() == b"original\r\n"
    assert git(second, "status", "--porcelain") == ""
