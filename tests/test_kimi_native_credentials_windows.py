"""Fork-owned tests for test_kimi_native_credentials, kept out of the upstream test file."""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

from omnigent.harnesses.kimi_native.credentials import render_kimi_hooks_toml


def test_render_hooks_toml_uses_native_windows_shell_quoting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnigent.native import shell as native_shell

    monkeypatch.setattr(native_shell, "IS_WINDOWS", True)
    toml = render_kimi_hooks_toml(
        bridge_dir=Path(r"C:\Users\test\Omnigent Native\bridge"),
        python_executable=r"C:\Program Files\Python312\python.exe",
    )

    parsed = tomllib.loads(toml)
    for hook in parsed["hooks"]:
        command = hook["command"]
        assert "'" not in command
        assert "C:/Program Files/Python312/python.exe" in command
        assert "C:/Users/test/Omnigent Native/bridge" in command
