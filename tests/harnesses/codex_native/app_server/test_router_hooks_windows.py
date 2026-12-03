"""Fork-owned tests for test_router_hooks, kept out of the upstream test file."""

from __future__ import annotations

from pathlib import Path

import pytest


def test_policy_hook_command_uses_native_windows_shell_quoting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Windows Codex must not receive POSIX single-quoted path arguments."""
    from omnigent.harnesses.codex_native.app_server import _codex_policy_hook_command
    from omnigent.native import shell as native_shell

    monkeypatch.setattr(native_shell, "IS_WINDOWS", True)
    command = _codex_policy_hook_command(
        Path(r"C:\Users\test\Omnigent Native\bridge"),
        r"C:\Program Files\Python312\python.exe",
    )

    assert "'" not in command
    assert "C:/Program Files/Python312/python.exe" in command
    assert "C:/Users/test/Omnigent Native/bridge" in command
