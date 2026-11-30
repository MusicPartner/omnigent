"""Codex Windows hook-command helper defers to POSIX formatting off Windows."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from omnigent.inner import codex_windows_env
from omnigent.native import shell as native_shell


def test_windows_hook_command_is_none_off_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(native_shell, "IS_WINDOWS", False)

    assert (
        codex_windows_env.windows_hook_command(
            "/bin/python", "pkg.hook", "evaluate-policy", Path("/b")
        )
        is None
    )


def test_windows_hook_command_quotes_for_windows_shell(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(native_shell, "IS_WINDOWS", True)
    bridge_dir = Path("C:/Users/a b/bridge")

    command = codex_windows_env.windows_hook_command(
        "C:\\Python 3\\python.exe", "pkg.hook", "evaluate-policy", bridge_dir
    )

    assert command == subprocess.list2cmdline(
        [
            "C:/Python 3/python.exe",
            "-I",
            "-m",
            "pkg.hook",
            "evaluate-policy",
            "--bridge-dir",
            str(bridge_dir).replace("\\", "/"),
        ]
    )
