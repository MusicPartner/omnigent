"""PowerShell rendering of native-wrapper resume commands on Windows."""

from __future__ import annotations

import pytest

from omnigent.native import _native_resume_hint as resume_hint


def test_windows_prefix_keeps_backslash_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(resume_hint, "IS_WINDOWS", True)
    monkeypatch.setenv("OMNIGENT_RESUME_COMMAND_PREFIX", r"C:\tools\omni.exe")

    command = resume_hint.format_native_resume_command(native_command="codex", session_id="conv_1")

    assert command == r"& 'C:\tools\omni.exe' 'codex' '--resume' 'conv_1'"


def test_posix_host_uses_upstream_quoting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(resume_hint, "IS_WINDOWS", False)
    monkeypatch.delenv("OMNIGENT_RESUME_COMMAND_PREFIX", raising=False)

    command = resume_hint.format_native_resume_command(native_command="codex", session_id="a b")

    assert command == "omnigent codex --resume 'a b'"
