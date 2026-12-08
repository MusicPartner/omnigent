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
from omnigent.server.host_registry import HostRegistry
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
        ({"policies": {"acp_all_tools": True}}, True),
        ({"policies": {"acp_all_tools": False}}, False),
        ({"policies": {"acp_all_tools": "true"}}, False),
        ({"policies": {}}, False),
        ({"policies": "on"}, False),
        ({}, False),
    ],
)
def test_config_key_is_on_only_for_a_boolean_true(
    config: dict[str, object], expected: bool
) -> None:
    assert setting.config_enabled(config) is expected


def test_launch_frame_round_trips_the_value() -> None:
    for value in (True, False):
        frame = HostLaunchRunnerFrame(
            request_id="r", binding_token="t", workspace="/w", acp_policy_all_tools=value
        )
        decoded = decode_host_frame(encode_host_frame(frame))
        assert isinstance(decoded, HostLaunchRunnerFrame)
        assert decoded.acp_policy_all_tools is value
    bare = decode_host_frame(
        encode_host_frame(HostLaunchRunnerFrame(request_id="r", binding_token="t", workspace="/w"))
    )
    assert isinstance(bare, HostLaunchRunnerFrame)
    assert bare.acp_policy_all_tools is None


def test_runner_environment_carries_the_value_only_when_sent() -> None:
    kwargs = {
        "server_url": "http://localhost:6767",
        "runner_id": "runner_x",
        "binding_token": "tok",
        "workspace": "/w",
        "parent_pid": 1,
    }
    assert _build_runner_env({}, acp_policy_all_tools=False, **kwargs)[STAMP] == "0"
    assert _build_runner_env({}, acp_policy_all_tools=True, **kwargs)[STAMP] == "1"
    assert STAMP not in _build_runner_env({}, **kwargs)


def test_registry_sends_the_server_value() -> None:
    registry = HostRegistry()
    assert registry.acp_policy_all_tools_launch_value() is None
    setting.configure_server(False)
    assert registry.acp_policy_all_tools_launch_value() is False
    setting.configure_server(True)
    assert registry.acp_policy_all_tools_launch_value() is True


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
    assert _client(True).get("/v1/acp-policy").json() == {"enabled": True, "effective": True}
    setting.configure_server(False)
    assert _client(True).get("/v1/acp-policy").json() == {"enabled": True, "effective": False}
    assert _client(False).get("/v1/acp-policy").json() == {"enabled": False, "effective": False}
