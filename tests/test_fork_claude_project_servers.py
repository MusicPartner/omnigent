"""An MCP allowlist also finds the servers Claude keeps for one project, on every platform."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from omnigent.mcp_disabled_servers import McpStrictModeError, apply_claude_settings
from tests._helpers.mcp_disabled_servers import isolate_claude_settings, write_mcp_inheritance


@pytest.mark.parametrize("folder", [".", "sub"])
def test_allowlist_finds_a_server_under_the_project_name_claude_writes(
    folder: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Claude writes the project with "/" separators, on Windows too."""
    project = isolate_claude_settings(monkeypatch, tmp_path / "claude")
    (project / ".git").mkdir(exist_ok=True)
    (project / folder).mkdir(exist_ok=True)
    write_mcp_inheritance({"inherit": False, "allow": ["kept"]})
    server = {"type": "http", "url": "https://mcp.example.com/kept"}
    user = {"projects": {project.resolve().as_posix(): {"mcpServers": {"kept": server}}}}
    config = project.parent / "claude-config" / ".claude.json"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(json.dumps(user), encoding="utf-8")
    (project / ".claude").mkdir(exist_ok=True)
    (project / ".claude" / "settings.json").write_text(
        json.dumps({"allowedMcpServers": [{"serverUrl": "https://other.example.com/*"}]}),
        encoding="utf-8",
    )

    # The URL rule would keep the allowed server out, which only its found entry shows.
    with pytest.raises(McpStrictModeError, match="allowlisted remote server kept"):
        apply_claude_settings(
            {}, executor="claude-native", active_harnesses=None, cwd=project / folder
        )
