"""Windows command splitting for the self-upgrade runner."""

from __future__ import annotations

import subprocess
import sys

import pytest
from rich.console import Console

from omnigent import update_check
from omnigent.native import shell as native_shell


def test_run_upgrade_command_keeps_windows_backslash_paths(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: list[list[str]] = []
    monkeypatch.setattr("omnigent._platform.IS_WINDOWS", True)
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
    monkeypatch.setattr("omnigent._platform.IS_WINDOWS", True)

    assert update_check._run_upgrade_command('python "oops', Console(stderr=True)) == -1


def test_pip_invocation_and_runner_preserve_windows_interpreter_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import subprocess as _subprocess

    from rich.console import Console

    import omnigent.update_check as update_check
    from omnigent.native import shell as native_shell

    monkeypatch.setattr(native_shell, "IS_WINDOWS", True)
    monkeypatch.setattr("omnigent._platform.IS_WINDOWS", True)
    monkeypatch.setattr(sys, "executable", r"C:\Program Files\Python312\python.exe")
    command = update_check._pip_invocation()
    assert command == '"C:/Program Files/Python312/python.exe" -m pip'

    captured: list[list[str]] = []

    def _fake_run(args: list[str], check: bool = False, env: object = None) -> object:
        captured.append(args)
        assert check is False
        # Only ``uv tool`` upgrades get a custom environment.
        assert env is None

        class _Result:
            returncode = 0

        return _Result()

    monkeypatch.setattr(_subprocess, "run", _fake_run)
    assert update_check._run_upgrade_command(command, Console(stderr=True)) == 0
    assert captured == [["C:/Program Files/Python312/python.exe", "-m", "pip"]]


def test_pip_invocation_pins_to_running_interpreter_with_posix_quoting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Off Windows, ``_pip_invocation`` POSIX-quotes ``sys.executable``."""
    monkeypatch.setattr(native_shell, "IS_WINDOWS", False)
    monkeypatch.setattr(sys, "executable", "/opt/venv/bin/python")
    assert update_check._pip_invocation() == "/opt/venv/bin/python -m pip"
    monkeypatch.setattr(sys, "executable", "/Applications/My App/python")
    assert update_check._pip_invocation() == "'/Applications/My App/python' -m pip"
    monkeypatch.setattr(sys, "executable", "")
    assert update_check._pip_invocation() == "pip"
