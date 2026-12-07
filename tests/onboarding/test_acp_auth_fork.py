"""Fork-owned tests for the ACP command check, kept out of the upstream test file."""

from __future__ import annotations

import pytest

from omnigent.onboarding import acp_auth


def test_a_full_windows_path_keeps_its_backslashes(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []
    monkeypatch.setattr("omnigent._platform.IS_WINDOWS", True)
    monkeypatch.setattr(acp_auth.shutil, "which", lambda name: seen.append(name) or name)

    assert acp_auth.command_binary_on_path(r'"C:\Tools\agent.exe" --acp')
    assert acp_auth.command_binary_on_path(r"C:\Tools\agent.exe --acp")
    assert seen == [r"C:\Tools\agent.exe", r"C:\Tools\agent.exe"]


def test_posix_splitting_is_unchanged_off_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []
    monkeypatch.setattr("omnigent._platform.IS_WINDOWS", False)
    monkeypatch.setattr(acp_auth.shutil, "which", lambda name: seen.append(name) or name)

    assert acp_auth.command_binary_on_path("'my agent' --acp")
    assert seen == ["my agent"]
    assert not acp_auth.command_binary_on_path("'unbalanced")
