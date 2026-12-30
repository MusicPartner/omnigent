from __future__ import annotations

import ctypes
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from omnigent import windows_paths

pytestmark = pytest.mark.windows_only


def _short_dir(tmp_path: Path) -> tuple[Path, str]:
    """A long-named directory and its 8.3 spelling; skips when 8.3 names are disabled."""
    long_dir = tmp_path / "directory with a long name"
    long_dir.mkdir()
    buffer = ctypes.create_unicode_buffer(32768)
    vars(ctypes)["WinDLL"]("kernel32").GetShortPathNameW(str(long_dir), buffer, len(buffer))
    if "~" not in buffer.value:
        pytest.skip("8.3 short names are disabled on this volume")
    return long_dir, buffer.value


def test_long_path_expands_short_names_and_keeps_missing_tail(tmp_path: Path) -> None:
    long_dir, short_dir = _short_dir(tmp_path)

    assert windows_paths.long_path(short_dir) == str(long_dir)
    missing_child = os.path.join(short_dir, "not-created")
    assert windows_paths.long_path(missing_child) == str(long_dir / "not-created")


def test_temp_variables_are_rewritten_in_long_form(tmp_path: Path) -> None:
    long_dir, short_dir = _short_dir(tmp_path)
    environ = {"TEMP": short_dir, "TMPDIR": short_dir, "PATH": short_dir}

    windows_paths.normalize_temp_environment(environ)

    assert environ == {"TEMP": str(long_dir), "TMPDIR": str(long_dir), "PATH": short_dir}


def test_long_temp_variables_are_left_alone(tmp_path: Path) -> None:
    environ = {"TEMP": str(tmp_path)}

    windows_paths.normalize_temp_environment(environ)

    assert environ == {"TEMP": str(tmp_path)}


def test_two_spellings_name_one_entry_only_where_the_folder_ignores_case(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "Repo").mkdir()
    (tmp_path / "Repo" / "file.txt").touch()
    file = tmp_path / "Repo" / "file.txt"

    assert windows_paths.same_entry(file, tmp_path / "REPO" / "FILE.txt")
    assert windows_paths.same_entry(file.with_name("new"), tmp_path / "REPO" / "new")
    # Nothing tells whether these would become one file or two.
    assert not windows_paths.same_entry(file.with_name("new"), file.with_name("NEW"))
    assert not windows_paths.same_entry(file, tmp_path / "Other" / "file.txt")

    # In a folder of WSL, or one with case sensitivity, each spelling is its own entry.
    monkeypatch.setattr(
        windows_paths.os, "lstat", lambda path: SimpleNamespace(st_ino=str(path), st_dev=1)
    )
    assert not windows_paths.same_entry(file, tmp_path / "REPO" / "file.txt")
    assert windows_paths.same_entry(file, str(file))


def test_verbatim_prefix_is_dropped_only_from_the_front() -> None:
    assert windows_paths.without_verbatim_prefix("\\\\?\\C:\\a\\b") == "C:\\a\\b"
    assert windows_paths.without_verbatim_prefix("\\\\?\\UNC\\host\\share\\x") == (
        "\\\\host\\share\\x"
    )
    assert windows_paths.without_verbatim_prefix("C:\\a\\\\?\\b") == "C:\\a\\\\?\\b"
