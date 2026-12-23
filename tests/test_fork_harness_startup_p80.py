"""The Copilot CLI's relay switches in ``omnigent._fork.harness_startup_copilot``."""

from __future__ import annotations

import pytest

from omnigent._fork.acp_launch_settings import ACP_OMNIGENT_MCP_SERVER
from omnigent.host import connect, harness_startup
from omnigent.inner import _acp_omnigent_mcp
from omnigent.onboarding import acp_auth


@pytest.mark.parametrize("configured", [None, True, False], ids=["default", "enabled", "disabled"])
@pytest.mark.parametrize("global_setting", ["1", "0", " False ", "NO"])
def test_acp_launch_report_honors_both_relay_switches(monkeypatch, configured, global_setting):
    agent = {"name": "Copilot CLI", "command": "copilot --acp", "omnigent_mcp": configured}
    config = {} if configured is None else {"acp": {"agents": [agent]}}
    monkeypatch.setattr(acp_auth, "load_config", lambda: config)
    monkeypatch.delenv(connect.RUNNER_ENV_PASSTHROUGH_ENV_VAR, raising=False)
    monkeypatch.setenv("OMNIGENT_ACP_MCP", global_setting)

    report = harness_startup.describe_harness_startup("acp:copilot-cli")
    expected = (
        [ACP_OMNIGENT_MCP_SERVER] if configured is not False and global_setting == "1" else []
    )
    assert report.session_mcp_servers == expected

    env = connect._build_runner_env(
        {"OMNIGENT_ACP_MCP": global_setting},
        server_url="",
        runner_id="",
        binding_token="",
        workspace="",
        parent_pid=0,
    )
    assert env["OMNIGENT_ACP_MCP"] == global_setting
    monkeypatch.setenv("OMNIGENT_ACP_MCP", env["OMNIGENT_ACP_MCP"])
    assert (configured is not False and _acp_omnigent_mcp._mcp_enabled()) == bool(expected)
