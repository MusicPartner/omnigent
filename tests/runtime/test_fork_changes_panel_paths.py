"""Changes-panel record paths are POSIX on every host, and an idle multi-repository workspace
asks for its runner instead of failing."""

from __future__ import annotations

import logging
import os
import subprocess
from pathlib import Path

import pytest

from omnigent._fork.repl_terminal_log import ModelAccessUnsupported, log_repl_create_failure
from omnigent.runtime.filesystem_registry import (
    GitStatusUnavailable,
    MultiRepositoryFilesystemRegistry,
    create_filesystem_registry,
)
from omnigent.workspace_fs import WorkspaceReader, WorkspaceReaderError
from omnigent.workspace_runner_required import RunnerRequired

_ENV = {
    **os.environ,
    "GIT_AUTHOR_NAME": "Test",
    "GIT_AUTHOR_EMAIL": "test@example.com",
    "GIT_COMMITTER_NAME": "Test",
    "GIT_COMMITTER_EMAIL": "test@example.com",
}


def _git(argv: list[str], cwd: Path, timeout: float = 10) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        ["git", *argv], cwd=cwd, timeout=timeout, capture_output=True, env=_ENV, check=True
    )


def _repo_with_nested_change(root: Path) -> None:
    root.mkdir(exist_ok=True)
    _git(["init"], root)
    nested = root / "docs" / "windows"
    nested.mkdir(parents=True)
    (nested / "NOTES.md").write_text("one\n")
    _git(["add", "."], root)
    _git(["commit", "-m", "init"], root)
    (nested / "NOTES.md").write_text("two\n")


def test_single_repository_paths_are_posix(tmp_path: Path) -> None:
    """A nested changed file is reported with ``/`` even when the OS separator is ``\\``."""
    _repo_with_nested_change(tmp_path)
    registry = create_filesystem_registry(tmp_path.resolve())
    paths = [r["path"] for r in registry.list_changed_files("s", limit=10)]
    assert paths == ["docs/windows/NOTES.md"]
    record = registry.get_changed_file("s", "docs/windows/NOTES.md")
    assert record is not None and record["path"] == "docs/windows/NOTES.md"
    assert registry.get_baseline("docs/windows/NOTES.md") == "one\n"


def test_multi_repository_paths_are_posix(tmp_path: Path) -> None:
    """Repository prefix and nested path both use ``/``; the same path reads back."""
    _repo_with_nested_change(tmp_path / "alpha")
    registry = create_filesystem_registry(tmp_path.resolve())
    assert isinstance(registry, MultiRepositoryFilesystemRegistry)
    reader = registry.with_git_runner(lambda argv, cwd, timeout: _git(argv, cwd, timeout))
    paths = [r["path"] for r in reader.list_changed_files("s", limit=10)]
    assert paths == ["alpha/docs/windows/NOTES.md"]
    record = reader.get_changed_file("s", "alpha/docs/windows/NOTES.md")
    assert record is not None and record["path"] == "alpha/docs/windows/NOTES.md"
    assert reader.get_baseline("alpha/docs/windows/NOTES.md") == "one\n"


def test_host_diff_accepts_posix_path(tmp_path: Path) -> None:
    """The host diff resolves a POSIX request path on any OS."""
    _repo_with_nested_change(tmp_path)
    payload = WorkspaceReader(tmp_path).diff("s", "docs/windows/NOTES.md")
    assert payload["before"] == "one\n"


def test_idle_multi_repository_workspace_needs_runner(tmp_path: Path) -> None:
    """Without a runner the host reader answers ``runner_required`` (503), not a 500."""
    _repo_with_nested_change(tmp_path / "alpha")
    reader = WorkspaceReader(tmp_path)
    with pytest.raises(WorkspaceReaderError) as changes_exc:
        reader.changes("s")
    assert (changes_exc.value.status, changes_exc.value.code) == (503, "runner_required")
    with pytest.raises(WorkspaceReaderError) as diff_exc:
        reader.diff("s", "alpha/docs/windows/NOTES.md")
    assert (diff_exc.value.status, diff_exc.value.code) == (503, "runner_required")


def test_runner_required_is_a_git_status_failure() -> None:
    """Other callers that catch ``GitStatusUnavailable`` keep working."""
    assert issubclass(RunnerRequired, GitStatusUnavailable)


def test_expected_model_access_refusal_logs_info_without_traceback(
    caplog: pytest.LogCaptureFixture,
) -> None:
    logger = logging.getLogger("test.repl")
    with caplog.at_level(logging.INFO, logger="test.repl"):
        log_repl_create_failure(logger, ModelAccessUnsupported("no sandbox"), "REPL for %s", "s1")
    assert [(r.levelno, r.exc_info) for r in caplog.records] == [(logging.INFO, None)]
    assert "REPL for s1" in caplog.records[0].getMessage()


def test_other_repl_failure_keeps_error_traceback(caplog: pytest.LogCaptureFixture) -> None:
    logger = logging.getLogger("test.repl")
    with caplog.at_level(logging.INFO, logger="test.repl"):
        log_repl_create_failure(logger, RuntimeError("boom"), "REPL for %s", "s1")
    assert [r.levelno for r in caplog.records] == [logging.ERROR]
    assert caplog.records[0].exc_info is not None
