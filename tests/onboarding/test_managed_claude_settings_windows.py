"""Where a company's Claude Code settings are looked for on Windows."""

from pathlib import Path

import pytest

from omnigent.onboarding import ambient


@pytest.mark.windows_only
@pytest.mark.usefixtures("claude_managed_settings")
def test_managed_files_are_read_from_claude_codes_folder_only() -> None:
    """Claude Code does not read the ``ProgramData`` folder of its older versions."""
    folder = Path("C:/Program Files/ClaudeCode")
    settings = ambient.claude_code_platform_managed_settings_paths()
    assert settings == (folder / "managed-settings.json",)
    assert ambient.claude_code_managed_mcp_paths() == (folder / "managed-mcp.json",)
