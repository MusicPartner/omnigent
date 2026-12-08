"""Azure DevOps Server hosts configured on the server and handed to runners at launch."""

from __future__ import annotations

from collections.abc import Iterator
from importlib import metadata

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from omnigent.git_providers import EnvInstances, reset_for_tests
from omnigent.git_providers import azure_devops_server_config as config
from omnigent.git_providers.azure_devops_server import server_hosts, server_support_enabled
from omnigent.host.connect import _build_runner_env
from omnigent.host.frames import (
    CAP_AZURE_DEVOPS_SERVER_CONFIG,
    HOST_CAPABILITIES,
    HostHelloFrame,
    HostLaunchRunnerFrame,
    decode_host_frame,
    encode_host_frame,
)
from omnigent.server.feature_flags import FeatureFlags, resolve_feature_flags
from omnigent.server.host_registry import HostRegistry
from omnigent.server.routes.azure_devops_server_settings import (
    create_azure_devops_server_settings_router,
)

HOSTS_ENV = config.HOSTS_ENV_VAR
FLAG = "azure_devops_server"


@pytest.fixture(autouse=True)
def clean_state(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(metadata, "entry_points", lambda **_: ())
    for name in (HOSTS_ENV, config.STAMP_ENV_VAR, "OMNIGENT_FEATURES"):
        monkeypatch.delenv(name, raising=False)
    config.configure_server(None)
    reset_for_tests()
    yield
    config.configure_server(None)
    reset_for_tests()


def authorities() -> list[str]:
    return [host.authority for host in server_hosts(EnvInstances())]


def test_split_entries_reads_lists_and_comma_strings() -> None:
    assert config.split_entries(" A.example.com/tfs, b.example.org:8443@7.0 ,,") == (
        "a.example.com/tfs",
        "b.example.org:8443@7.0",
    )
    assert config.split_entries(["A.example.com", "a.example.com", 7, " "]) == ("a.example.com",)
    assert config.split_entries(None) == ()
    assert config.split_entries({"a": 1}) == ()


def test_effective_entries_reads_the_config_key() -> None:
    cfg = {"azure_devops": {"server_hosts": ["devops.example.com/tfs"]}}
    assert config.effective_entries(cfg, {}) == ("devops.example.com/tfs",)
    assert config.effective_entries({"azure_devops": "oops"}, {}) == ()
    assert config.effective_entries({}, {}) == ()


def test_environment_wins_over_the_config_key() -> None:
    cfg = {"azure_devops": {"server_hosts": ["config.example.com"]}}
    assert config.effective_entries(cfg, {HOSTS_ENV: "env.example.com"}) == ("env.example.com",)
    # A blank variable counts as unset.
    assert config.effective_entries(cfg, {HOSTS_ENV: " "}) == ("config.example.com",)


def test_parse_stamp_accepts_only_a_well_formed_payload() -> None:
    assert config.parse_stamp(
        '{"enabled": true, "hosts": ["A.example.com"]}'
    ) == config.ServerStamp(True, ("a.example.com",))
    for raw in (None, "", "not json", "[]", '{"hosts": []}', '{"enabled": "yes"}'):
        assert config.parse_stamp(raw) is None


def test_launch_stamp_is_sent_only_with_hosts_and_the_feature_on() -> None:
    assert config.launch_stamp(True) is None
    config.configure_server(config.ServerStamp(True, ("devops.example.com/tfs",)))
    assert config.launch_stamp(True) == {"enabled": True, "hosts": ["devops.example.com/tfs"]}
    assert config.launch_stamp(False) is None
    config.configure_server(config.ServerStamp(True, ()))
    assert config.launch_stamp(True) is None


def test_runner_recognises_server_hosts_from_the_stamp_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stamp = '{"enabled": true, "hosts": ["devops.example.com/tfs@7.0"]}'
    monkeypatch.setenv(config.STAMP_ENV_VAR, stamp)
    assert server_support_enabled()
    [host] = server_hosts(EnvInstances())
    assert (host.authority, host.prefix, host.api_version) == ("devops.example.com", "tfs", "7.0")


def test_host_environment_list_is_merged_with_the_stamp(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(
        config.STAMP_ENV_VAR, '{"enabled": true, "hosts": ["b.example.com", "c.example.com"]}'
    )
    monkeypatch.setenv(HOSTS_ENV, "a.example.com,b.example.com")
    assert authorities() == ["a.example.com", "b.example.com", "c.example.com"]


def test_stamped_flag_off_ignores_every_list(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(config.STAMP_ENV_VAR, '{"enabled": false, "hosts": ["b.example.com"]}')
    monkeypatch.setenv(HOSTS_ENV, "a.example.com")
    assert not server_support_enabled()
    assert authorities() == []


def test_host_flag_wins_over_the_stamped_value(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(config.STAMP_ENV_VAR, '{"enabled": true, "hosts": ["b.example.com"]}')
    monkeypatch.setenv("OMNIGENT_FEATURES", f"-{FLAG}")
    assert authorities() == []
    monkeypatch.setenv(config.STAMP_ENV_VAR, '{"enabled": false, "hosts": ["b.example.com"]}')
    monkeypatch.setenv("OMNIGENT_FEATURES", FLAG)
    assert authorities() == ["b.example.com"]


def test_without_a_stamp_the_host_keeps_its_own_flag_and_list(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(HOSTS_ENV, "a.example.com")
    assert authorities() == []
    monkeypatch.setenv("OMNIGENT_FEATURES", FLAG)
    assert authorities() == ["a.example.com"]


def test_services_hosts_in_the_stamp_are_never_server_hosts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(config.STAMP_ENV_VAR, '{"enabled": true, "hosts": ["dev.azure.com"]}')
    assert authorities() == []


def test_launch_frame_carries_the_stamp_over_the_wire() -> None:
    stamp = {"enabled": True, "hosts": ["devops.example.com/tfs"]}
    frame = HostLaunchRunnerFrame(
        request_id="req_1", binding_token="tok", workspace="/w", azure_devops_server=stamp
    )
    decoded = decode_host_frame(encode_host_frame(frame))
    assert isinstance(decoded, HostLaunchRunnerFrame)
    assert decoded.azure_devops_server == stamp
    bare = decode_host_frame(
        encode_host_frame(HostLaunchRunnerFrame(request_id="r", binding_token="t", workspace="/w"))
    )
    assert isinstance(bare, HostLaunchRunnerFrame)
    assert bare.azure_devops_server is None


def test_runner_environment_gets_the_stamp_only_when_sent() -> None:
    kwargs = {
        "server_url": "http://localhost:6767",
        "runner_id": "runner_x",
        "binding_token": "tok",
        "workspace": "/w",
        "parent_pid": 1,
    }
    stamp = {"enabled": True, "hosts": ["devops.example.com"]}
    env = _build_runner_env({}, azure_devops_server=stamp, **kwargs)
    assert config.parse_stamp(env[config.STAMP_ENV_VAR]) == config.ServerStamp(
        True, ("devops.example.com",)
    )
    assert config.STAMP_ENV_VAR not in _build_runner_env({}, **kwargs)


def test_registry_launch_config_follows_the_server_flag() -> None:
    config.configure_server(config.ServerStamp(True, ("devops.example.com",)))
    on = HostRegistry(feature_flags=resolve_feature_flags({"OMNIGENT_FEATURES": FLAG}))
    assert on.azure_devops_server_launch_config() == {
        "enabled": True,
        "hosts": ["devops.example.com"],
    }
    assert HostRegistry(feature_flags=FeatureFlags()).azure_devops_server_launch_config() is None


def test_host_advertises_the_capability() -> None:
    assert CAP_AZURE_DEVOPS_SERVER_CONFIG in HOST_CAPABILITIES


class _Socket:
    def __getattr__(self, name: str) -> object:
        raise AttributeError(name)


def _client(flag_on: bool, capabilities: dict[str, list[str]]) -> TestClient:
    registry = HostRegistry()
    for host_id, caps in capabilities.items():
        hello = HostHelloFrame(
            version="0.1.0", frame_protocol_version=1, name=f"name-{host_id}", capabilities=caps
        )
        registry.register(host_id, _Socket(), hello, owner="owner")
    app = FastAPI()
    flags = resolve_feature_flags({"OMNIGENT_FEATURES": FLAG if flag_on else ""})
    app.state.feature_flags = flags
    app.state.host_registry = registry
    app.include_router(create_azure_devops_server_settings_router(), prefix="/v1")
    return TestClient(app)


def test_route_lists_hosts_and_per_host_recognition() -> None:
    config.configure_server(
        config.ServerStamp(True, ("tools.example.org:8443@7.0", "devops.example.com/tfs"))
    )
    client = _client(True, {"h_new": [CAP_AZURE_DEVOPS_SERVER_CONFIG], "h_old": []})
    body = client.get("/v1/azure-devops-server").json()
    assert body["enabled"] is True
    assert body["hosts"] == [
        {"authority": "devops.example.com", "prefix": "tfs", "api_version": None},
        {"authority": "tools.example.org:8443", "prefix": "", "api_version": "7.0"},
    ]
    recognizes = {h["host_id"]: h["recognizes"] for h in body["connected_hosts"]}
    assert recognizes == {"h_new": True, "h_old": False}
    assert "token" not in str(body).lower()


def test_route_reports_nothing_while_the_flag_is_off() -> None:
    config.configure_server(config.ServerStamp(False, ("devops.example.com",)))
    body = (
        _client(False, {"h": [CAP_AZURE_DEVOPS_SERVER_CONFIG]})
        .get("/v1/azure-devops-server")
        .json()
    )
    assert body == {"enabled": False, "hosts": [], "connected_hosts": []}


def test_route_with_no_configured_hosts_is_empty_but_enabled() -> None:
    body = _client(True, {}).get("/v1/azure-devops-server").json()
    assert body == {"enabled": True, "hosts": [], "connected_hosts": []}
