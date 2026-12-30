"""A server that the company manages runs in Claude Code, whatever a person switched before."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from omnigent.host import mcp_inventory
from omnigent.mcp_disabled_servers import (
    ServerKey,
    apply_claude_settings,
    claude_loaded_anyway,
    set_disabled,
)


@pytest.mark.parametrize("executor", ["claude-native", "claude-sdk"])
def test_a_launch_does_not_deny_a_managed_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, executor: str
) -> None:
    monkeypatch.setenv("OMNIGENT_CONFIG_HOME", str(tmp_path / "config"))
    managed = tmp_path / "managed-mcp.json"
    managed.write_text(json.dumps({"mcpServers": {"docs": {"command": "tool"}}}), encoding="utf-8")
    monkeypatch.setattr(mcp_inventory, "_managed_mcp_paths", lambda: (managed,))
    for key in (
        ServerKey("claude", "docs"),
        ServerKey("claude", "docs", "toolkit@example"),
        ServerKey("claude", "tickets"),
    ):
        set_disabled(key, True)

    settings = apply_claude_settings(
        {} if executor == "claude-native" else None,  # type: ignore[call-overload]
        executor=executor,
        active_harnesses=["claude"],
    )

    denied = (settings if isinstance(settings, dict) else json.loads(settings))["deniedMcpServers"]
    names = sorted(entry["serverName"] for entry in denied)
    assert names == ["plugin:toolkit@example:docs", "tickets"]
    assert claude_loaded_anyway(["docs", "tickets"], active_harnesses=["claude"]) == ("tickets",)
