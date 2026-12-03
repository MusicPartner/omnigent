"""PowerShell rendering of native-wrapper resume commands on Windows."""

from __future__ import annotations

import pytest

from omnigent.native import _native_resume_hint as resume_hint
from omnigent.native._native_resume_hint import format_native_resume_command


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


def test_format_native_resume_command_uses_native_windows_quoting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnigent.native import _native_resume_hint as resume_hint
    from omnigent.native import shell as native_shell

    monkeypatch.delenv("OMNIGENT_RESUME_COMMAND_PREFIX", raising=False)
    monkeypatch.setattr(resume_hint, "IS_WINDOWS", True)
    monkeypatch.setattr(native_shell, "IS_WINDOWS", True)

    command = format_native_resume_command(
        native_command="codex",
        server=r"C:\Omnigent Native\server",
        session_id="conversation with spaces",
    )

    assert command == (
        "& 'omnigent' 'codex' '--server' 'C:\\Omnigent Native\\server' "
        "'--resume' 'conversation with spaces'"
    )
