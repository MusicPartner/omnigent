"""Fork-owned tests for native_cost_popup, kept out of the upstream test file."""

from __future__ import annotations

import pytest

from omnigent.native import windows_cost_popup


def test_popup_command_returns_none_when_pwsh_is_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("omnigent._platform.IS_WINDOWS", True)
    monkeypatch.setattr(windows_cost_popup.shutil, "which", lambda _name: None)
    assert windows_cost_popup.build_popup_command(["python", "-I", "-m", "module"]) is None
