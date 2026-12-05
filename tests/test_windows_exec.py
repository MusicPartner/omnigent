"""PATH-only executable resolution ignores files planted in the current directory."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from omnigent import windows_exec


def test_planted_executable_in_cwd_is_not_resolved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    planted = tmp_path / "tool.exe"
    planted.write_bytes(b"")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(shutil, "which", lambda name: str(planted))
    monkeypatch.setenv("PATH", str(tmp_path / "elsewhere"))

    assert windows_exec.resolve_on_path("tool") is None


def test_env_override_is_serialized_and_restored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os
    import threading

    planted = tmp_path / "tool.exe"
    planted.write_bytes(b"")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", str(tmp_path / "elsewhere"))
    monkeypatch.delenv(windows_exec.NO_CWD_SEARCH, raising=False)
    monkeypatch.setattr(shutil, "which", lambda name: str(planted))

    threads = [
        threading.Thread(target=windows_exec.resolve_on_path, args=("tool",)) for _ in range(8)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert windows_exec.NO_CWD_SEARCH not in os.environ
