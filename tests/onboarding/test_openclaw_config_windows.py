"""Fork-owned tests for openclaw_config, kept out of the upstream test file."""

from __future__ import annotations

from pathlib import Path

import pytest

from omnigent.onboarding.openclaw_config import discover_openclaw_agents


def test_command_path_with_spaces_uses_native_windows_quoting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnigent.native import shell as native_shell

    monkeypatch.setattr(native_shell, "IS_WINDOWS", True)
    acpx = tmp_path / "config.json"
    acpx.write_text(
        r'{"agents": {"Helper": {"command": "C:\\Program Files\\helper.exe", '
        r'"args": ["--acp"]}}}',
        encoding="utf-8",
    )

    discovery = discover_openclaw_agents(acpx_path=acpx, openclaw_path=tmp_path / "missing.json")

    assert discovery.errors == ()
    assert discovery.agents[0].command_line == '"C:/Program Files/helper.exe" --acp'
