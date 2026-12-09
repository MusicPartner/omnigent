"""Cursor hook command and project key wrappers from omnigent/_fork/windows_cursor_bridge.py."""

from __future__ import annotations

import shlex
from pathlib import Path

import pytest

from omnigent.harnesses.cursor_native import bridge as cursor_bridge
from omnigent.native import shell as native_shell

_PYTHON = "C:/Program Files/Python/python.exe"


def test_cursor_hook_command_uses_windows_join(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(native_shell, "IS_WINDOWS", True)
    config = cursor_bridge.build_hooks_config(Path("C:/bridge dir"), python_executable=_PYTHON)
    command = config["hooks"]["stop"][0]["command"]
    assert command.startswith(f'"{_PYTHON}" -I -m ')
    assert command.endswith('--bridge-dir "C:/bridge dir"')


def test_cursor_hook_command_is_posix_join_elsewhere(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(native_shell, "IS_WINDOWS", False)
    config = cursor_bridge.build_hooks_config(Path("bridge dir"), python_executable="/usr/bin/py")
    expected = shlex.join(
        [
            "/usr/bin/py",
            "-I",
            "-m",
            cursor_bridge._USAGE_HOOK_MODULE,
            "record-usage",
            "--bridge-dir",
            str(Path("bridge dir")),
        ]
    )
    assert config == {"version": 1, "hooks": {"stop": [{"command": expected}]}}


def test_cursor_project_key_splits_windows_and_posix_separators() -> None:
    assert cursor_bridge.cursor_project_key(Path("C:/Users/me/work")) == "C:-Users-me-work"
    assert cursor_bridge.cursor_project_key(Path("/Users/corey.zumar")) == "Users-corey.zumar"
    assert cursor_bridge.cursor_project_key(Path("/")) == "root"
