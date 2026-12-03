"""Fork-owned tests for test_hermes_native_bridge, kept out of the upstream test file."""

from __future__ import annotations

from pathlib import Path

import pytest

from omnigent.harnesses.hermes_native import bridge as b


def test_write_policy_hook_config_uses_native_windows_interpreter_quoting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Hermes' shell wrapper must preserve a spaced Windows interpreter path."""
    from omnigent.native import shell as native_shell

    monkeypatch.setattr(native_shell, "IS_WINDOWS", True)
    monkeypatch.setattr(b.sys, "executable", r"C:\Program Files\Python312\python.exe")
    bridge_dir = tmp_path / "bridge"
    bridge_dir.mkdir()

    hermes_home = b.write_policy_hook_config(bridge_dir, "http://localhost:6767", "session-123")
    wrapper_text = (hermes_home / "omnigent-policy-hook.sh").read_text()

    assert 'exec "C:/Program Files/Python312/python.exe"' in wrapper_text
    assert "C:\\Program Files\\Python312" not in wrapper_text
