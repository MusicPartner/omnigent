"""Fork-owned Windows tests for native_cost_popup, kept out of the upstream test file."""

from __future__ import annotations

import base64
import json
from typing import Any

import pytest

from omnigent.native import native_cost_popup, windows_cost_popup


def test_popup_command_uses_native_windows_interpreter_quoting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A Windows interpreter path remains executable in the popup shell."""
    from omnigent.native import shell as native_shell

    monkeypatch.setattr(native_shell, "IS_WINDOWS", True)
    monkeypatch.setattr("omnigent._platform.IS_WINDOWS", True)
    monkeypatch.setattr(windows_cost_popup.shutil, "which", lambda _: "pwsh.exe")
    monkeypatch.setattr(native_cost_popup, "_list_tmux_clients", lambda _s, _t: ["client"])
    spawned: list[list[str]] = []

    class _FakePopen:
        def __init__(self, cmd: list[str], **_kw: Any) -> None:
            spawned.append(cmd)

    import subprocess

    monkeypatch.setattr(subprocess, "Popen", _FakePopen)
    native_cost_popup.launch_blocked_notice(
        r"C:\Temp\socket.sock",
        "main",
        message="over budget",
        python_executable=r"C:\Program Files\Omnigent\.venv\Scripts\python.exe",
    )

    assert spawned
    inner = spawned[0][-1]
    assert inner.startswith("& 'C:\\Program Files\\Omnigent\\.venv\\Scripts\\python.exe' ")
    assert "runpy.run_module" in inner


def test_popup_command_encodes_literal_argv_tail_for_powershell(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The Windows leaf passes an ASCII payload to the isolated UTF-8 consumer."""
    captured: dict[str, Any] = {}
    argv = [
        r"C:\Program Files\Omnigent\python.exe",
        "-I",
        "-m",
        "old.module",
        "--message",
        "Grüße $env:PATH; 'quoted'\n雪",
    ]

    def capture_shell(parts: list[str], *, consumer: str | None = None) -> str:
        captured["parts"] = parts
        captured["consumer"] = consumer
        return "captured command"

    monkeypatch.setattr("omnigent._platform.IS_WINDOWS", True)
    monkeypatch.setattr(windows_cost_popup.shutil, "which", lambda name: "pwsh.exe")
    monkeypatch.setattr(windows_cost_popup, "shell_join", capture_shell)
    command = windows_cost_popup.build_popup_command(argv)

    assert command == "captured command"
    assert captured["consumer"] == "powershell"
    parts = captured["parts"]
    assert parts[:5] == [argv[0], "-I", "-X", "utf8", "-c"]
    assert "runpy.run_module('omnigent.native.native_cost_popup',run_name='__main__')" in parts[5]
    assert "sys.argv=['omnigent.native.native_cost_popup',*json.loads" in parts[5]
    assert parts[6].isascii()
    assert json.loads(base64.b64decode(parts[6])) == argv[4:]
