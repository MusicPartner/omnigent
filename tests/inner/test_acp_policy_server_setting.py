"""The server decides whether every Copilot CLI tool call goes to policies."""

from __future__ import annotations

import logging
from collections.abc import Iterator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from omnigent.host.connect import _build_runner_env
from omnigent.host.frames import HostLaunchRunnerFrame, decode_host_frame, encode_host_frame
from omnigent.inner import acp_copilot_policy_hook as hook
from omnigent.inner import acp_policy_server_setting as setting
from omnigent.server.feature_flags import resolve_feature_flags
from omnigent.server.routes.acp_policy_settings import create_acp_policy_settings_router

FLAG = "acp_policy_all_tools"
STAMP = setting.STAMP_ENV_VAR


@pytest.fixture(autouse=True)
def clean_state() -> Iterator[None]:
    setting.configure_server(None)
    setting._logged_source = None
    yield
    setting.configure_server(None)
    setting._logged_source = None


@pytest.mark.parametrize(
    ("config", "expected"),
    [
        ({"acp_policy": {"all_tools": True}}, True),
        ({"acp_policy": {"all_tools": False}}, False),
        ({"acp_policy": {}}, None),
        ({"acp_policy": None}, None),
        ({}, None),
    ],
)
def test_config_key_reads_a_boolean_or_nothing(
    config: dict[str, object], expected: bool | None
) -> None:
    assert setting.config_value(config) is expected


@pytest.mark.parametrize(
    "config",
    [
        {"acp_policy": {"all_tools": "true"}},
        {"acp_policy": {"all_tools": 1}},
        {"acp_policy": "on"},
        {"acp_policy": True},
    ],
)
def test_non_boolean_config_key_stops_server_start(config: dict[str, object]) -> None:
    with pytest.raises(ValueError, match=r"acp_policy\.all_tools"):
        setting.server_launch_value(True, config)


def test_enabled_config_still_parses_the_server_default_policies() -> None:
    from omnigent.spec.parser import parse_default_policies

    # The ``policies`` section holds named default policies, so the setting must live outside it.
    config = {"acp_policy": {"all_tools": True}, "policies": {}}
    assert setting.config_value(config) is True
    assert parse_default_policies(config.get("policies")) == []


def _launch_env(binding_token: str) -> dict[str, str]:
    """Encode a launch frame as the server, decode it as the host, build the runner env."""
    frame = HostLaunchRunnerFrame(request_id="r", binding_token=binding_token, workspace="/w")
    decode_host_frame(encode_host_frame(frame))
    return _build_runner_env(
        {},
        server_url="http://localhost:6767",
        runner_id="runner_x",
        binding_token=binding_token,
        workspace="/w",
        parent_pid=1,
    )


def test_runner_environment_carries_the_server_value_only_when_set() -> None:
    assert STAMP not in _launch_env("tok_unset")
    setting.configure_server(False)
    assert _launch_env("tok_off")[STAMP] == "0"
    setting.configure_server(True)
    assert _launch_env("tok_on")[STAMP] == "1"


def test_server_value_beats_the_host_flag() -> None:
    assert hook.opted_in({"OMNIGENT_FEATURES": "", STAMP: "1"}) is True
    assert hook.opted_in({"OMNIGENT_FEATURES": FLAG, STAMP: "0"}) is False


@pytest.mark.parametrize(
    ("features", "expected"), [(FLAG, True), ("", False), (f"-{FLAG}", False)]
)
def test_without_a_server_value_the_host_flag_decides(features: str, expected: bool) -> None:
    assert hook.opted_in({"OMNIGENT_FEATURES": features}) is expected
    assert hook.opted_in({"OMNIGENT_FEATURES": features, STAMP: "garbage"}) is expected


def test_the_deciding_source_is_logged_once(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO, logger=setting.logger.name):
        hook.opted_in({STAMP: "1"})
        hook.opted_in({STAMP: "0"})
    assert [r.getMessage() for r in caplog.records].count(
        "copilot policy hook: server decides (all tool calls to policies: True)"
    ) == 1
    assert len(caplog.records) == 1


def _client(flag_on: bool) -> TestClient:
    app = FastAPI()
    app.state.feature_flags = resolve_feature_flags({"OMNIGENT_FEATURES": FLAG if flag_on else ""})
    app.include_router(create_acp_policy_settings_router(), prefix="/v1")
    return TestClient(app)


def test_route_reports_the_effective_value() -> None:
    setting.configure_server(True)
    assert _client(True).get("/v1/acp-policy").json() == {
        "enabled": True,
        "effective": True,
        "source": "server",
    }
    setting.configure_server(False)
    assert _client(True).get("/v1/acp-policy").json() == {
        "enabled": True,
        "effective": False,
        "source": "server",
    }
    assert _client(False).get("/v1/acp-policy").json() == {
        "enabled": False,
        "effective": False,
        "source": "server",
    }
    setting.configure_server(None)
    assert _client(True).get("/v1/acp-policy").json() == {
        "enabled": True,
        "effective": False,
        "source": "hosts",
    }


@pytest.mark.parametrize(
    ("feature_on", "config", "expected"),
    [
        # Upgrading from a release where each host's flag decided: no key keeps that behaviour.
        (True, {}, None),
        (False, {}, None),
        (True, {"acp_policy": {"all_tools": True}}, True),
        (True, {"acp_policy": {"all_tools": False}}, False),
        # With the server feature off each host's flag decides, whatever the key says.
        (False, {"acp_policy": {"all_tools": True}}, None),
        (False, {"acp_policy": {"all_tools": False}}, None),
    ],
)
def test_server_sends_a_value_only_when_the_config_sets_the_key(
    feature_on: bool, config: dict[str, object], expected: bool | None
) -> None:
    assert setting.server_launch_value(feature_on, config) is expected


def test_key_ignored_with_the_feature_off_logs_a_warning(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger=setting.logger.name):
        setting.server_launch_value(False, {"acp_policy": {"all_tools": True}})
        setting.server_launch_value(True, {"acp_policy": {"all_tools": True}})
    assert [record.levelno for record in caplog.records] == [logging.WARNING]
    assert "acp_policy.all_tools" in caplog.records[0].getMessage()
