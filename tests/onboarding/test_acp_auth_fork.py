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


def test_copilot_cli_agent_reports_file_mentions_by_default() -> None:
    config = {"acp": {"agents": [{"name": "GitHub Copilot CLI", "command": "copilot --acp"}]}}

    assert acp_auth.acp_file_mentions_map(config)["acp:copilot-cli"] is True


@pytest.mark.parametrize(
    "command",
    ['"C:/Program Files/gh/copilot.cmd" --acp', "copilot.exe --acp"],
)
def test_copilot_binary_paths_default_to_file_mentions(command: str) -> None:
    config = {"acp": {"agents": [{"name": "Copilot", "command": command}]}}

    assert acp_auth.acp_file_mentions_map(config)["acp:copilot-cli"] is True


@pytest.mark.parametrize("command", ["coder acp", "copilot-helper --acp"])
def test_other_agents_stay_opted_out_of_file_mentions(command: str) -> None:
    config = {"acp": {"agents": [{"name": "Other", "command": command}]}}

    assert acp_auth.acp_file_mentions_map(config) == {
        "acp:copilot-cli": True,  # the built-in agent
        "acp:other": False,
    }


def test_explicit_config_value_overrides_the_copilot_default() -> None:
    agents = [
        {"name": "Copilot Off", "command": "copilot --acp", "workspace_file_mentions": False},
        {"name": "Coder", "command": "coder acp", "workspace_file_mentions": True},
    ]

    assert acp_auth.acp_file_mentions_map({"acp": {"agents": agents}}) == {
        "acp:copilot-cli": True,  # the built-in agent
        "acp:copilot-cli--copilot-off": False,
        "acp:copilot-off": False,  # its id before the program decided it
        "acp:coder": True,
    }


def test_copilot_opt_out_survives_a_settings_save() -> None:
    opted_out = {"name": "Copilot", "command": "copilot --acp", "workspace_file_mentions": False}
    entries = acp_auth.acp_agents({"acp": {"agents": [opted_out]}})

    saved = acp_auth.acp_agents_settings(entries)

    assert saved == {"acp": {"agents": [opted_out]}}
    assert acp_auth.acp_file_mentions_map(saved)["acp:copilot-cli--copilot"] is False


def test_copilot_default_is_not_written_back_on_save() -> None:
    entries = acp_auth.acp_agents(
        {"acp": {"agents": [{"name": "Copilot", "command": "copilot --acp"}]}}
    )

    assert acp_auth.acp_agents_settings(entries) == {
        "acp": {"agents": [{"name": "Copilot", "command": "copilot --acp"}]}
    }
