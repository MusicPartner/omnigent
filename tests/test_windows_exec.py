"""PATH-only executable resolution ignores files planted in the current directory."""

from __future__ import annotations

import ctypes
import os
import shutil
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest

from omnigent import windows_exec


@pytest.fixture
def planted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """A working program in the current folder, in a process Windows lets search there."""
    name = "omnigent-planted-tool"
    shutil.copy(
        Path(os.environ["SYSTEMROOT"]) / "System32" / "whoami.exe", tmp_path / f"{name}.exe"
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv(windows_exec.NO_CWD_SEARCH, raising=False)
    # Importing Omnigent protected this process below ``os.environ``; undo it there too.
    ctypes.windll.kernel32.SetEnvironmentVariableW(windows_exec.NO_CWD_SEARCH, None)
    yield name
    windows_exec.ignore_current_directory()


@pytest.mark.skipif(os.name != "nt", reason="only Windows searches the current directory")
def test_a_program_planted_in_the_current_folder_is_not_run(planted: str) -> None:
    assert subprocess.run([planted], capture_output=True, check=True).stdout
    windows_exec.ignore_current_directory()
    with pytest.raises(FileNotFoundError):
        subprocess.run([planted], capture_output=True, check=False)
    assert shutil.which(planted) is None
    assert windows_exec.resolve_on_path(planted) is None


@pytest.mark.skipif(os.name != "nt", reason="only Windows searches the current directory")
def test_an_agents_shell_still_finds_a_script_in_its_own_folder(planted: str) -> None:
    windows_exec.ignore_current_directory()
    assert windows_exec.NO_CWD_SEARCH not in os.environ
    command = f'cmd /d /c "{planted}"'
    assert subprocess.run(command, env=dict(os.environ), capture_output=True, check=True).stdout


@pytest.mark.skipif(os.name != "nt", reason="only Windows searches the current directory")
def test_a_relative_path_entry_is_not_resolved(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shutil, "which", lambda name: f".\\{name}.exe")
    assert windows_exec.resolve_on_path("tool") is None
