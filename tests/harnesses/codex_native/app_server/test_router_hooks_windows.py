"""Fork-owned tests for test_router_hooks, kept out of the upstream test file."""

from __future__ import annotations

from pathlib import Path

import pytest


def _policy_hook_command(monkeypatch: pytest.MonkeyPatch) -> str:
    from omnigent.harnesses.codex_native.app_server import _codex_policy_hook_command
    from omnigent.native import shell as native_shell

    monkeypatch.setattr(native_shell, "IS_WINDOWS", True)
    return _codex_policy_hook_command(
        Path(r"C:\Users\test\Omnigent Native\bridge"),
        r"C:\Program Files\Python312\python.exe",
    )


def test_policy_hook_command_uses_short_paths_without_quotes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Codex runs hooks in PowerShell, which rejects a quoted program followed by arguments."""
    from omnigent.inner import codex_windows_env

    short_names = {"Program Files": "PROGRA~1", "Omnigent Native": "OMNIGE~1"}

    def short_path(path: str) -> str:
        for long_name, short_name in short_names.items():
            path = path.replace(long_name, short_name)
        return path

    monkeypatch.setattr(codex_windows_env, "_short_path", short_path)

    command = _policy_hook_command(monkeypatch)

    assert '"' not in command and "'" not in command
    assert command.startswith("C:/PROGRA~1/Python312/python.exe -X utf8 -I -m ")
    assert command.endswith("evaluate-policy --bridge-dir C:/Users/test/OMNIGE~1/bridge")


def test_policy_hook_command_falls_back_to_the_powershell_call_operator(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnigent.inner import codex_windows_env

    monkeypatch.setattr(codex_windows_env, "_short_path", lambda path: None)

    command = _policy_hook_command(monkeypatch)

    assert command.startswith("& 'C:/Program Files/Python312/python.exe' '-X' 'utf8' '-I'")
    assert "'C:/Users/test/Omnigent Native/bridge'" in command
