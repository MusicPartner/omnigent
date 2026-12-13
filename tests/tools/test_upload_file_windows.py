"""File uploads on Windows open the file without following a link or junction."""

from __future__ import annotations

import errno
import os
from pathlib import Path

import pytest

from omnigent.tools.builtins.upload_file import safe_open, safe_resolve
from tests._helpers.windows_reparse_points import (
    convert_after_hold,
    convert_to_junction,
    without_normalized_names,
)

pytestmark = pytest.mark.skipif(os.name != "nt", reason="NTFS handles and junctions")


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    root = tmp_path / "workspace"
    (root / "a").mkdir(parents=True)
    (root / "a" / "report.txt").write_bytes(b"mine")
    return root


@pytest.fixture
def outside(tmp_path: Path) -> Path:
    root = tmp_path / "outside"
    root.mkdir()
    (root / "report.txt").write_bytes(b"secret")
    return root


def test_a_regular_file_is_read(workspace: Path) -> None:
    with safe_open(safe_resolve("a/report.txt", workspace), workspace) as handle:
        assert handle.read() == b"mine"


def test_a_junction_swapped_in_after_the_check_is_not_followed(
    workspace: Path, outside: Path
) -> None:
    resolved = safe_resolve("a/report.txt", workspace)
    (workspace / "a" / "report.txt").unlink()
    convert_to_junction(workspace / "a", outside)

    with pytest.raises(OSError):
        with safe_open(resolved, workspace) as handle:
            handle.read()


def test_a_directory_converted_during_the_open_is_not_followed(
    workspace: Path, outside: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnigent.tools.builtins import windows_upload_file

    resolved = safe_resolve("a/report.txt", workspace)
    (workspace / "a" / "report.txt").unlink()
    convert_after_hold(monkeypatch, windows_upload_file, workspace / "a", outside)

    with pytest.raises(OSError):
        safe_open(resolved, workspace)


def test_links_directories_and_missing_files_are_refused(workspace: Path, outside: Path) -> None:
    import _winapi

    _winapi.CreateJunction(str(outside), str(workspace / "link"))  # type: ignore[attr-defined]

    with pytest.raises(OSError):
        safe_open(workspace / "link", workspace)
    with pytest.raises(ValueError, match="Not a regular file"):
        safe_open(workspace / "a", workspace)
    with pytest.raises(ValueError, match="Not a regular file"):
        safe_open(workspace, workspace)
    with pytest.raises(FileNotFoundError):
        safe_open(workspace / "a" / "missing.txt", workspace)


def test_without_normalized_names_a_file_is_still_read(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    without_normalized_names(monkeypatch)

    with safe_open(safe_resolve("a/report.txt", workspace), workspace) as handle:
        assert handle.read() == b"mine"


def test_the_file_is_closed_when_wrapping_it_fails(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnigent.tools.builtins import windows_upload_file

    def refuse(fd: int, mode: str) -> object:
        raise OSError(errno.EMFILE, "Too many open files")

    with monkeypatch.context() as patched:
        patched.setattr(windows_upload_file.os, "fdopen", refuse)
        with pytest.raises(OSError):
            safe_open(workspace / "a" / "report.txt", workspace)
    # A leaked handle without delete sharing would refuse this.
    (workspace / "a" / "report.txt").unlink()
