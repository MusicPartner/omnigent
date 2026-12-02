"""Windows command splitting for the self-upgrade runner."""

from __future__ import annotations

import subprocess

import pytest
from rich.console import Console

from omnigent import update_check
from omnigent.native import shell as native_shell


def test_run_upgrade_command_keeps_windows_backslash_paths(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: list[list[str]] = []
    monkeypatch.setattr(update_check, "IS_WINDOWS", True)
    monkeypatch.setattr(native_shell, "IS_WINDOWS", True)
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda argv, **_kw: captured.append(list(argv)) or subprocess.CompletedProcess(argv, 0),
    )

    code = update_check._run_upgrade_command(
        r'"C:\Program Files\py\python.exe" -m pip install -U omnigent',
        Console(stderr=True),
    )

    assert code == 0
    assert captured[0][0] == r"C:\Program Files\py\python.exe"


def test_run_upgrade_command_unbalanced_quotes_fail_to_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(update_check, "IS_WINDOWS", True)

    assert update_check._run_upgrade_command('python "oops', Console(stderr=True)) == -1
