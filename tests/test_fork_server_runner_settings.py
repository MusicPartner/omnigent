"""Server settings carried on the launch-runner frame into the runner's environment."""

from __future__ import annotations

import json
from collections.abc import Iterator

import pytest

from omnigent._fork import server_runner_settings as settings
from omnigent.git_providers import azure_devops_server_config as ado_config
from omnigent.host.connect import _build_runner_env
from omnigent.host.frames import (
    HOST_CAPABILITIES,
    HostLaunchRunnerFrame,
    decode_host_frame,
    encode_host_frame,
)
from omnigent.inner import acp_policy_server_setting as acp_setting

ADO_ENV = ado_config.STAMP_ENV_VAR
ACP_ENV = acp_setting.STAMP_ENV_VAR


@pytest.fixture(autouse=True)
def clean_state() -> Iterator[None]:
    ado_config.configure_server(None)
    acp_setting.configure_server(None)
    settings._pending.clear()
    yield
    ado_config.configure_server(None)
    acp_setting.configure_server(None)
    settings._pending.clear()


def _configure_both() -> None:
    ado_config.configure_server(ado_config.ServerStamp(True, ("devops.example.com/tfs",)))
    acp_setting.configure_server(True)


def _frame(binding_token: str = "tok") -> HostLaunchRunnerFrame:
    return HostLaunchRunnerFrame(request_id="req_1", binding_token=binding_token, workspace="/w")


def _runner_env(binding_token: str) -> dict[str, str]:
    return _build_runner_env(
        {},
        server_url="http://localhost:6767",
        runner_id="runner_x",
        binding_token=binding_token,
        workspace="/w",
        parent_pid=1,
    )


def _launch_text(**extra: object) -> str:
    payload = json.loads(encode_host_frame(_frame()))
    payload.update(extra)
    return json.dumps(payload)


def test_launch_frame_carries_the_configured_server_values() -> None:
    _configure_both()
    payload = json.loads(encode_host_frame(_frame()))
    assert payload["azure_devops_server"] == {"enabled": True, "hosts": ["devops.example.com/tfs"]}
    assert payload["acp_policy_all_tools"] is True


def test_launch_frame_carries_nothing_without_server_values() -> None:
    payload = json.loads(encode_host_frame(_frame()))
    assert "azure_devops_server" not in payload
    assert "acp_policy_all_tools" not in payload


def test_decoded_values_reach_that_runner_environment_once() -> None:
    _configure_both()
    decode_host_frame(encode_host_frame(_frame("tok")))
    env = _runner_env("tok")
    assert ado_config.parse_stamp(env[ADO_ENV]) == ado_config.ServerStamp(
        True, ("devops.example.com/tfs",)
    )
    assert env[ACP_ENV] == "1"
    again = _runner_env("tok")
    assert ADO_ENV not in again
    assert ACP_ENV not in again


def test_another_binding_token_gets_no_values() -> None:
    _configure_both()
    decode_host_frame(encode_host_frame(_frame("tok")))
    env = _runner_env("other")
    assert ADO_ENV not in env
    assert ACP_ENV not in env


def test_malformed_values_are_ignored() -> None:
    decode_host_frame(_launch_text(azure_devops_server="x", acp_policy_all_tools="yes"))
    env = _runner_env("tok")
    assert ADO_ENV not in env
    assert ACP_ENV not in env


def test_a_false_value_is_still_stamped() -> None:
    acp_setting.configure_server(False)
    decode_host_frame(encode_host_frame(_frame("tok")))
    assert _runner_env("tok")[ACP_ENV] == "0"


def test_present_payload_keys_are_kept() -> None:
    acp_setting.configure_server(True)
    payload: dict[str, object] = {"kind": "host.launch_runner", "acp_policy_all_tools": False}
    settings.add_to_launch_payload(payload)
    assert payload["acp_policy_all_tools"] is False


def test_other_frame_kinds_get_no_values() -> None:
    _configure_both()
    payload: dict[str, object] = {"kind": "host.hello"}
    settings.add_to_launch_payload(payload)
    assert payload == {"kind": "host.hello"}


def test_pending_launches_are_capped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "_MAX_PENDING", 2)
    for token in ("a", "b", "c"):
        settings.remember(token, {"acp_policy_all_tools": True})
    assert list(settings._pending) == ["b", "c"]
    assert settings.take("a") == {}
    assert settings.take(None) == {}


def test_two_hundred_concurrent_launches_keep_their_settings() -> None:
    acp_setting.configure_server(True)
    for index in range(200):
        decode_host_frame(encode_host_frame(_frame(f"tok-{index}")))
    assert _runner_env("tok-0")[ACP_ENV] == "1"


def test_host_advertises_the_capability() -> None:
    assert "azure_devops_server_config" in HOST_CAPABILITIES


def test_frame_round_trip_is_unchanged() -> None:
    _configure_both()
    frame = HostLaunchRunnerFrame(
        request_id="req_1",
        binding_token="tok",
        workspace="/w",
        session_id="conv_1",
        harness="claude-sdk",
        superseded_runner_ids=("runner_old",),
    )
    assert decode_host_frame(encode_host_frame(frame)) == frame
