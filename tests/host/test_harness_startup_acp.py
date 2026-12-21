"""Launch settings for builtin and configured ACP agents."""

import os
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from omnigent._fork.acp_launch_settings import ACP_OMNIGENT_MCP_SERVER, VALUE_NOT_SHOWN
from omnigent._platform import IS_WINDOWS
from omnigent.harnesses.claude_native.bridge import _MCP_SERVER_NAME
from omnigent.host import connect
from omnigent.host import harness_startup as startup
from omnigent.host.harness_startup import (
    HarnessEnvironment,
    HarnessStartup,
    describe_harness_startup,
    launch_settings_supported,
)
from omnigent.onboarding import acp_auth

SECRET = "sk-test-secret-value"


def _tool(directory, name):
    """Create an executable named *name* in *directory* and return its path."""
    tool = directory / (f"{name}.exe" if IS_WINDOWS else name)
    tool.write_text("")
    tool.chmod(0o755)
    return tool


@pytest.fixture
def host(monkeypatch, tmp_path):
    """A host whose PATH holds the grok binary, with an editable ``acp:`` config."""
    cfg: dict = {}
    runner_env = {"PATH": str(tmp_path), "XAI_API_KEY": SECRET}
    monkeypatch.setattr(startup, "load_global_config", lambda: {"harness": {}})
    monkeypatch.setattr(acp_auth, "load_config", lambda: cfg)
    monkeypatch.setattr(connect, "_build_runner_env", lambda *args, **kwargs: dict(runner_env))
    monkeypatch.setattr("omnigent._platform._cli_fallback_dirs", list)
    tool = _tool(tmp_path, "grok")
    return SimpleNamespace(cfg=cfg, env=runner_env, tool=tool)


def _grok_agent(**overrides):
    entry = {
        "name": "Grok Build",
        "command": "grok agent stdio",
        "env_passthrough": ["XAI_API_KEY"],
    }
    entry.update(overrides)
    return {"acp": {"agents": [entry]}}


def test_builtin_row_reports_command_and_passthrough_names_only(host):
    result = describe_harness_startup("grok")

    assert result.command == "grok"
    assert result.args == ["agent", "stdio"]
    assert result.arg_count == 2
    assert result.command_source == "default"
    assert result.configured_command is None
    assert result.configured_args is None
    assert os.path.samefile(result.resolved_path, host.tool)
    assert result.environment == HarnessEnvironment(
        inherit=False, variables={"XAI_API_KEY": VALUE_NOT_SHOWN}, unset=[]
    )
    assert result.session_mcp_servers == [ACP_OMNIGENT_MCP_SERVER]


def test_builtin_row_without_binary_on_path_has_no_resolved_path(host, tmp_path):
    host.env["PATH"] = str(tmp_path / "empty")

    result = describe_harness_startup("grok")

    assert result.command == "grok"
    assert result.resolved_path is None


def test_builtin_row_with_omnigent_mcp_disabled_offers_no_servers(host):
    result = describe_harness_startup("jcode")

    assert result.command == "jcode"
    assert result.args == ["acp"]
    assert result.environment == HarnessEnvironment(inherit=False, variables={}, unset=[])
    assert result.session_mcp_servers == []


def test_unknown_acp_slug_raises_value_error(host):
    with pytest.raises(ValueError, match="not reported"):
        describe_harness_startup("acp:no-such-agent")


def test_configured_entry_reports_argument_count_and_passthrough_names(host):
    host.cfg.update(_grok_agent())

    result = describe_harness_startup("acp:grok-build")

    assert result.command == "grok"
    assert result.arg_count == 2
    assert result.command_source == "config"
    assert result.args is result.configured_command is result.configured_args is None
    assert result.environment == HarnessEnvironment(
        inherit=False, variables={"XAI_API_KEY": VALUE_NOT_SHOWN}, unset=[]
    )
    assert result.session_mcp_servers == [ACP_OMNIGENT_MCP_SERVER]


def test_configured_entry_with_omnigent_mcp_disabled_offers_no_servers(host):
    host.cfg.update(_grok_agent(omnigent_mcp=False))

    assert describe_harness_startup("acp:grok-build").session_mcp_servers == []


def test_values_never_appear_in_startup_frame(host):
    import json

    from omnigent.host.frames import HostHarnessStartupFrame, encode_host_frame
    from tests.host.test_connect import _make_host_process

    host.cfg.update(_grok_agent(command=f"grok --api-key {SECRET}"))
    request = HostHarnessStartupFrame("startup", "acp:grok-build")
    dumped = encode_host_frame(_make_host_process()._handle_harness_startup(request))
    report = json.loads(dumped)["startup"]
    assert report["command"] == "grok"
    assert report["arg_count"] == 2
    assert not {"args", "configured_command", "configured_args"}.intersection(report)
    builtin = describe_harness_startup("grok").model_dump_json()

    assert SECRET not in dumped
    assert SECRET not in builtin
    assert VALUE_NOT_SHOWN in dumped


def test_mcp_server_name_is_the_one_the_relay_offers():
    assert ACP_OMNIGENT_MCP_SERVER == _MCP_SERVER_NAME


def test_native_harness_leaves_mcp_names_unreported(host):
    assert describe_harness_startup("codex-native").session_mcp_servers is None


@pytest.mark.parametrize(
    "harness,supported",
    [
        ("claude-native", True),
        ("codex-native", True),
        ("grok", True),
        ("grok-build", True),
        ("jcode", True),
        ("acp:grok-build", True),
        ("acp:no-such-agent", False),
        ("acp:", False),
        ("gemini-native", False),
    ],
)
def test_launch_settings_supported_truth_table(host, harness, supported):
    host.cfg.update(_grok_agent())

    assert launch_settings_supported(harness) is supported


def test_older_shape_validates_without_mcp_names():
    older = HarnessStartup.model_validate(
        {"command": "claude", "resolved_path": None, "command_source": "default", "arg_count": 0}
    )

    assert older.session_mcp_servers is None
    assert "session_mcp_servers" not in older.model_dump()


def test_reported_mcp_names_are_serialized_and_strict():
    startup_result = HarnessStartup(
        command="grok",
        resolved_path=None,
        command_source="default",
        arg_count=0,
        session_mcp_servers=["omnigent"],
    )

    assert startup_result.model_dump()["session_mcp_servers"] == ["omnigent"]
    with pytest.raises(ValidationError):
        HarnessStartup(
            command="grok",
            resolved_path=None,
            command_source="default",
            arg_count=0,
            session_mcp_servers=[1],
        )
