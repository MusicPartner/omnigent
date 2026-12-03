"""Fork-owned tests for native_cost_popup, kept out of the upstream test file."""

from __future__ import annotations

import pytest

from omnigent.native import native_cost_popup


def test_popup_command_returns_none_when_pwsh_is_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(native_cost_popup, "IS_WINDOWS", True)
    monkeypatch.setattr(native_cost_popup.shutil, "which", lambda _name: None)
    assert native_cost_popup._popup_command(["python", "-I", "-m", "module"]) is None
