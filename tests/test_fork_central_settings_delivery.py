"""Central settings reach runners through the launch stamp and hosts through their own frame.

Covers the launch stamp (old keys unchanged, new keys added, nothing while off), the host
frame (decode, apply, push only to capable hosts), the readers that follow the central value,
and the Azure DevOps Server list in the host process.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from omnigent._fork import server_runner_settings as runner_settings
from omnigent._fork.azure_devops_settings import CAP_AZURE_DEVOPS_SERVER
from omnigent._fork.central_settings import host, registry, state
from omnigent._fork.central_settings.registry import ENFORCED, HOST_DECIDES
from omnigent._fork.claude_usage import CAP_CLAUDE_USAGE
from omnigent.git_providers import azure_devops_server_config as ado_config
from omnigent.host import frames
from omnigent.inner import acp_policy_server_setting as acp_setting
from omnigent.runtime import strict_secrets
from omnigent.server.feature_flags import Feature
from tests._helpers.fork_central_settings import (
    CHOICE,
    NUMBER,
    TEXT,
    VALUE_CASES,
    ValueCase,
    flagged_settings,
    register_only,
)

PRIVACY_ENV = "OMNIGENT_SERVER_OUTBOUND_PRIVACY"
HOSTS_ENV = "OMNIGENT_SERVER_AZURE_DEVOPS_SERVER"
ACP_ENV = "OMNIGENT_SERVER_ACP_POLICY_ALL_TOOLS"
SECRET_ENV = "OMNIGENT_SERVER_REQUEST_SECRET"
FAIL_CLOSED_ENV = "OMNIGENT_SERVER_CREDENTIALS_FAIL_CLOSED"
HTTPS_REMOTE = "https://devops.example.com/Coll/Proj/_git/Repo"


class _Store:
    def __init__(self, rows: dict[str, Any]) -> None:
        self.rows = rows
        self.reads = 0

    def read_all(self) -> dict[str, Any]:
        self.reads += 1
        return dict(self.rows)

    def cached(self) -> dict[str, Any]:
        return dict(self.rows)

    def write(self, *args: Any, **kwargs: Any) -> None:
        raise AssertionError("delivery tests never write")


def _row(mode: str, value: Any) -> SimpleNamespace:
    return SimpleNamespace(mode=mode, value=value, updated_by=None, updated_at="")


@pytest.fixture(autouse=True)
def clean_state(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    for name in (
        "OMNIGENT_FEATURES",
        PRIVACY_ENV,
        ACP_ENV,
        HOSTS_ENV,
        SECRET_ENV,
        FAIL_CLOSED_ENV,
        "OMNIGENT_GIT_PROVIDER_AZURE_DEVOPS_HOSTS",
        "RUNNER_SERVER_URL",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OMNIGENT_DATA_DIR", str(tmp_path / "state"))
    state.configure_server(None)
    state._applied = state._server_address = None
    runner_settings._pending.clear()
    yield
    state.configure_server(None)
    state._applied = state._server_address = None
    runner_settings._pending.clear()


def _serve(
    rows: dict[str, Any] | None = None,
    *,
    features: frozenset[Feature] = frozenset(),
    config: dict[str, object] | None = None,
) -> state.CentralSettings:
    return state.build_central_settings(
        config=config or {},
        environ={},
        store=_Store(rows or {}),  # type: ignore[arg-type]
        feature_enabled=lambda feature: feature in features,
    )


def _launch_payload() -> dict[str, Any]:
    return {"kind": "host.launch_runner", "binding_token": "tok-1", "harness": "claude-sdk"}


# launch stamp


def test_a_launch_frame_carries_nothing_while_every_feature_is_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    register_only(monkeypatch, *flagged_settings())
    store = _Store({"outbound_privacy": _row(ENFORCED, True)})
    state.build_central_settings(
        config={"acp_policy": {"all_tools": True}},
        environ={},
        store=store,  # type: ignore[arg-type]
        feature_enabled=lambda feature: False,
    )
    payload = _launch_payload()
    runner_settings.add_to_launch_payload(payload)
    assert payload == _launch_payload()
    assert store.reads == 0


def test_a_launch_frame_carries_each_enforced_value_in_its_wire_form() -> None:
    _serve(
        {
            "outbound_privacy": _row(ENFORCED, True),
            "acp_policy_all_tools": _row(ENFORCED, False),
            "azure_devops_server": _row(ENFORCED, ["devops.example.com/tfs"]),
            "request_secret": _row(HOST_DECIDES, True),
        },
        features=frozenset(
            {
                Feature.OUTBOUND_PRIVACY,
                Feature.ACP_POLICY_ALL_TOOLS,
                Feature.AZURE_DEVOPS_SERVER,
                Feature.REQUEST_SECRET,
            }
        ),
    )
    payload = _launch_payload()
    runner_settings.add_to_launch_payload(payload)
    assert payload["outbound_privacy"] is True
    assert payload["acp_policy_all_tools"] is False
    assert payload["azure_devops_server"] == {"enabled": True, "hosts": ["devops.example.com/tfs"]}
    assert "request_secret" not in payload


def test_a_launch_frame_keeps_keys_the_payload_already_has() -> None:
    _serve(
        {"outbound_privacy": _row(ENFORCED, True)}, features=frozenset({Feature.OUTBOUND_PRIVACY})
    )
    payload = {**_launch_payload(), "outbound_privacy": False}
    runner_settings.add_to_launch_payload(payload)
    assert payload["outbound_privacy"] is False


def test_the_runner_environment_gets_each_value_once_and_then_forgets_it() -> None:
    frame = {
        **_launch_payload(),
        "outbound_privacy": True,
        "acp_policy_all_tools": False,
        "azure_devops_server": {"enabled": True, "hosts": ["devops.example.com/tfs"]},
        "request_secret": True,
    }
    runner_settings.remember("tok-1", frame)
    env = runner_settings.take("tok-1")
    assert env == {
        PRIVACY_ENV: "1",
        ACP_ENV: "0",
        HOSTS_ENV: '{"enabled": true, "hosts": ["devops.example.com/tfs"]}',
        SECRET_ENV: "1",
    }
    assert runner_settings.take("tok-1") == {}


def test_malformed_values_and_other_tokens_get_nothing() -> None:
    runner_settings.remember(
        "tok-2",
        {**_launch_payload(), "outbound_privacy": "yes", "azure_devops_server": {"hosts": []}},
    )
    assert runner_settings.take("tok-2") == {}
    assert runner_settings.take("tok-unknown") == {}
    assert runner_settings.take(None) == {}


@pytest.mark.parametrize("case", VALUE_CASES)
def test_each_type_reaches_a_runner_through_the_launch_frame(
    case: ValueCase, monkeypatch: pytest.MonkeyPatch
) -> None:
    setting = case.setting
    register_only(monkeypatch, setting)
    _serve({setting.name: _row(ENFORCED, case.stored)})
    payload = _launch_payload()
    runner_settings.add_to_launch_payload(payload)
    runner_settings.remember("tok-1", json.loads(json.dumps(payload)))
    env = runner_settings.take("tok-1")
    assert env == {setting.env_var: case.env_text}

    state.configure_server(None)  # a runner process has no server view
    central = state.central_value(setting.name, env)
    assert central == setting.normalize(case.given)
    assert registry.effective_value(setting.name, "local", central) == central


def test_a_runner_ignores_malformed_values_of_each_type(monkeypatch: pytest.MonkeyPatch) -> None:
    register_only(monkeypatch, NUMBER, TEXT)
    frame = {**_launch_payload(), "example_number": "9", "example_text": "a\nb"}
    runner_settings.remember("tok-1", frame)
    assert runner_settings.take("tok-1") == {}
    env = {NUMBER.env_var: "501", TEXT.env_var: ""}
    assert state.central_value("example_number", env) is None
    assert state.central_value("example_text", env) is None


def test_an_older_host_ignores_settings_it_does_not_know() -> None:
    """The real registry has none of the example settings, as an older host has not."""
    launch = {**_launch_payload(), "example_number": 5, "request_secret": True}
    runner_settings.remember("tok-1", launch)
    assert runner_settings.take("tok-1") == {SECRET_ENV: "1"}
    host.apply_frame_text(_settings_frame({"example_text": "cli", "outbound_privacy": True}))
    assert state.applied_values() == {"outbound_privacy": True}


def test_the_host_advertises_the_central_capability_with_the_old_ones() -> None:
    capabilities = runner_settings.advertise_capability([])
    assert set(capabilities) == {
        registry.CAP_CENTRAL_SETTINGS,
        CAP_AZURE_DEVOPS_SERVER,
        acp_setting.CAP_HOST_SETTING,
        CAP_CLAUDE_USAGE,
    }


# host frame


def test_the_host_frame_round_trips_and_skips_settings_hosts_do_not_take() -> None:
    text = host.encode_frame(
        host.HostCentralSettingsFrame(
            {
                "outbound_privacy": True,
                "request_secret": True,
                "azure_devops_server": ["a.example.com"],
            }
        )
    )
    frame = host.wrap_decode_host_frame(frames.decode_host_frame)(text)
    assert isinstance(frame, host.HostCentralSettingsFrame)
    assert frame.settings == {"outbound_privacy": True, "azure_devops_server": ("a.example.com",)}


@pytest.mark.parametrize("case", VALUE_CASES)
def test_each_type_reaches_the_host_process_and_its_next_start(
    case: ValueCase, monkeypatch: pytest.MonkeyPatch
) -> None:
    register_only(monkeypatch, case.setting)
    central = _serve({case.setting.name: _row(ENFORCED, case.stored)})
    sent: list[str] = []
    conn = SimpleNamespace(
        hello=SimpleNamespace(capabilities=[registry.CAP_CENTRAL_SETTINGS]),
        enqueue=sent.append,
    )
    host.push_to_host(central, conn)
    state.configure_server(None)
    host.apply_frame_text(sent[0])
    assert state.central_value(case.setting.name, {}) == case.setting.normalize(case.given)
    state._applied = None  # a fresh process reads the state file
    assert state.central_value(case.setting.name, {}) == case.setting.normalize(case.given)


@pytest.mark.parametrize("value", ["9", 501])
def test_a_host_ignores_a_frame_with_a_malformed_number(
    value: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    register_only(monkeypatch, NUMBER, CHOICE)
    state.apply_host_values({"example_choice": "low"})
    host.apply_frame_text(_settings_frame({"example_number": value, "example_choice": "high"}))
    assert state.applied_values() == {"example_choice": "low"}


def test_other_frames_take_the_original_decode_path() -> None:
    decode = host.wrap_decode_host_frame(frames.decode_host_frame)
    with pytest.raises(ValueError, match="unknown host frame kind"):
        decode(json.dumps({"kind": "host.no_such_frame"}))
    with pytest.raises(ValueError):
        decode("not json")


def test_a_frame_with_a_bad_value_is_refused() -> None:
    with pytest.raises(ValueError):
        host.decode_frame_object(
            {"kind": host.HOST_FRAME_KIND, "settings": {"outbound_privacy": False}}
        )
    with pytest.raises(ValueError, match="must be an object"):
        host.decode_frame_object({"kind": host.HOST_FRAME_KIND, "settings": []})


class _Hello:
    """Stands in for the hello frame type the encode hook watches for."""


@dataclass
class _HostProcess:
    seen: list[object] = field(default_factory=list)

    def _raise_connection_error_from_raw(self, raw: str) -> None:
        self.seen.append(raw)

    def _encode_frame(self, frame: object) -> str:
        self.seen.append(state.central_value("outbound_privacy"))
        return "encoded"


def _settings_frame(settings: dict[str, Any]) -> str:
    return host.encode_frame(host.HostCentralSettingsFrame(settings))


def test_the_host_applies_its_frame_after_the_connection_frame_check() -> None:
    original = _HostProcess._raise_connection_error_from_raw
    receive = host.wrap_connection_frames(original)
    process = _HostProcess()
    raw = _settings_frame({"outbound_privacy": True})
    receive(process, raw)
    assert process.seen == [raw]
    assert state.central_value("outbound_privacy") is True

    receive(process, '{"kind": "host.stat", "note": "host.central_settings"}')
    assert len(process.seen) == 2
    assert state.central_value("outbound_privacy") is True
    assert receive.__name__ == original.__name__


def test_a_connection_error_is_raised_before_any_value_applies() -> None:
    def refuse(self: object, raw: str) -> None:
        raise RuntimeError("refused")

    with pytest.raises(RuntimeError, match="refused"):
        host.wrap_connection_frames(refuse)(object(), _settings_frame({"outbound_privacy": True}))
    assert state.central_value("outbound_privacy") is None


def test_a_malformed_frame_or_a_failed_write_keeps_the_tunnel_and_the_values(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    receive = host.wrap_connection_frames(_HostProcess._raise_connection_error_from_raw)
    state.apply_host_values({"outbound_privacy": True})
    receive(_HostProcess(), json.dumps({"kind": host.HOST_FRAME_KIND, "settings": []}))
    assert state.central_value("outbound_privacy") is True

    def fail(values: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(state, "apply_host_values", fail)
    receive(_HostProcess(), _settings_frame({"outbound_privacy": False}))


def test_a_reconnect_forgets_kept_values_until_the_server_sends_them_again() -> None:
    state.apply_host_values({"outbound_privacy": True})
    encode = host.wrap_encode_frame(_HostProcess._encode_frame, _Hello)
    process = _HostProcess()

    assert encode(process, object()) == "encoded"
    assert process.seen == [True]
    assert encode(process, _Hello()) == "encoded"
    assert process.seen == [True, None]
    assert state.applied_values() == {}
    assert json.loads(state._applied_path().read_text(encoding="utf-8")) == {"settings": {}}

    receive = host.wrap_connection_frames(_HostProcess._raise_connection_error_from_raw)
    receive(process, _settings_frame({"outbound_privacy": True}))
    assert state.central_value("outbound_privacy") is True


def test_a_connect_writes_nothing_when_no_value_was_kept() -> None:
    host.wrap_encode_frame(_HostProcess._encode_frame, _Hello)(_HostProcess(), _Hello())
    assert not state._applied_path().exists()


# two servers on one machine

SERVER_A = "https://a.example.com"
SERVER_B = "https://b.example.com"


def _new_process(monkeypatch: pytest.MonkeyPatch, runner_of: str | None = None) -> None:
    """Forget what this process knows; a runner is told its host's server."""
    state._applied = None
    state._server_address = None
    if runner_of is None:
        monkeypatch.delenv("RUNNER_SERVER_URL", raising=False)
    else:
        monkeypatch.setenv("RUNNER_SERVER_URL", runner_of)


def _connect_and_receive(server_url: str, settings: dict[str, Any]) -> None:
    """A host of *server_url* says hello and gets that server's frame."""
    encode = host.wrap_encode_frame(lambda _self, _frame: "", _Hello)
    encode(SimpleNamespace(_server_url=server_url), _Hello())
    host.apply_frame_text(_settings_frame(settings))


def test_each_server_keeps_its_own_values_on_one_machine(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _connect_and_receive(SERVER_A, {"outbound_privacy": True})
    _new_process(monkeypatch)  # the second host
    _connect_and_receive(SERVER_B, {})

    _new_process(monkeypatch, runner_of=SERVER_A)
    assert state.central_value("outbound_privacy") is True
    _new_process(monkeypatch, runner_of=SERVER_B)
    assert state.central_value("outbound_privacy") is None
    # A process that knows no server, as an older client, reads the last push as before.
    _new_process(monkeypatch)
    assert state.central_value("outbound_privacy") is None


def test_the_shared_file_becomes_the_first_connected_servers_values_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state.apply_host_values({"outbound_privacy": True})  # written before this update

    _new_process(monkeypatch)
    state.use_server(SERVER_A + "/")
    assert state.central_value("outbound_privacy") is True
    _new_process(monkeypatch)
    state.use_server(SERVER_B)
    assert state.central_value("outbound_privacy") is None
    _new_process(monkeypatch)
    assert state.central_value("outbound_privacy") is True


def test_the_host_process_hooks_sit_on_its_hello_and_connection_frame_methods() -> None:
    from omnigent.host import connect

    assert connect.HostProcess._encode_frame.__wrapped__.__qualname__.startswith("HostProcess.")
    process = object.__new__(connect.HostProcess)
    process._raise_connection_error_from_raw(_settings_frame({"outbound_privacy": True}))
    assert state.central_value("outbound_privacy") is True
    with pytest.raises(connect.HostConnectError):
        process._raise_connection_error_from_raw(
            frames.encode_host_frame(
                frames.HostConnectionErrorFrame(stage="hello", error="refused", retryable=False)
            )
        )
    # The frame also reaches the upstream dispatcher, which must keep ignoring it.
    asyncio.run(process._dispatch_host_frame(object(), host.HostCentralSettingsFrame({})))


class _SettingsTunnel:
    """A tunnel that delivers one central settings frame after the hello, then closes."""

    def __init__(self, frame: str) -> None:
        self.frames = [frame]
        self.privacy_at_send: list[object] = []

    async def send(self, data: str) -> None:
        self.privacy_at_send.append(state.central_value("outbound_privacy"))

    async def recv(self) -> str:
        if self.frames:
            return self.frames.pop()
        raise ConnectionError("test disconnect")


async def test_the_host_receive_loop_forgets_at_hello_and_applies_the_servers_frame(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Re-hook ``_encode_frame`` / ``_raise_connection_error_from_raw`` if this fails.

    ``HostProcess._serve_frames`` is not fingerprinted; the central settings ride on
    the hello's encode and on the receive loop's connection-frame check.
    """
    from omnigent.host import connect
    from omnigent.host.identity import HostIdentity

    state.apply_host_values({"outbound_privacy": False})
    process = connect.HostProcess(
        identity=HostIdentity(host_id="host_central", name="central-test"),
        server_url="http://localhost:8000",
    )
    monkeypatch.setattr(process, "_start_capability_discovery", lambda: None)
    tunnel = _SettingsTunnel(_settings_frame({"outbound_privacy": True}))

    with pytest.raises(ConnectionError, match="test disconnect"):
        await process._serve_frames(tunnel)  # type: ignore[arg-type]

    assert tunnel.privacy_at_send[0] is None, "kept values must be forgotten before the hello"
    assert state.central_value("outbound_privacy") is True, "the receive loop must apply the frame"


def test_a_host_is_pushed_the_values_only_when_it_advertises_the_capability() -> None:
    central = _serve(
        {"outbound_privacy": _row(ENFORCED, True)},
        features=frozenset({Feature.OUTBOUND_PRIVACY}),
    )
    capable = SimpleNamespace(
        hello=SimpleNamespace(capabilities=[registry.CAP_CENTRAL_SETTINGS]),
        sent=[],
        enqueue=lambda data, **_: capable.sent.append(data),
    )
    older = SimpleNamespace(
        hello=SimpleNamespace(capabilities=[]), sent=[], enqueue=lambda data, **_: None
    )
    host.push_to_host(central, capable)
    host.push_to_host(central, older)
    assert len(capable.sent) == 1
    assert json.loads(capable.sent[0])["settings"] == {"outbound_privacy": True}


def test_nothing_is_pushed_while_every_feature_is_off() -> None:
    central = _serve({"outbound_privacy": _row(ENFORCED, True)}, features=frozenset())
    sent: list[str] = []
    conn = SimpleNamespace(
        hello=SimpleNamespace(capabilities=[registry.CAP_CENTRAL_SETTINGS]),
        enqueue=sent.append,
    )
    host.push_to_host(central, conn)
    assert sent == []


# readers follow the central value


def test_outbound_privacy_follows_an_enforced_central_value_on_every_process() -> None:
    from omnigent._fork.outbound_privacy import outbound_privacy_enabled

    assert outbound_privacy_enabled() is False
    state.apply_host_values({"outbound_privacy": True})
    assert outbound_privacy_enabled() is True
    state.apply_host_values({})
    assert outbound_privacy_enabled() is False


def test_a_runner_follows_its_stamped_privacy_value_even_with_its_own_flag_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnigent._fork.outbound_privacy import outbound_privacy_enabled

    monkeypatch.setenv(PRIVACY_ENV, "1")
    assert outbound_privacy_enabled() is True
    # Privacy is stricter locally: an enforced "off" cannot turn off a host whose flag is on.
    monkeypatch.setenv(PRIVACY_ENV, "0")
    monkeypatch.setenv("OMNIGENT_FEATURES", "outbound_privacy")
    assert outbound_privacy_enabled() is True


def test_the_server_applies_its_own_privacy_value_with_its_feature_on() -> None:
    from omnigent._fork.outbound_privacy import outbound_privacy_enabled

    _serve(
        {"outbound_privacy": _row(ENFORCED, True)}, features=frozenset({Feature.OUTBOUND_PRIVACY})
    )
    assert outbound_privacy_enabled() is True


def test_fail_closed_and_the_secret_tool_follow_their_stamped_values(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnigent.inner import request_secret_tool

    monkeypatch.setenv(FAIL_CLOSED_ENV, "1")
    assert strict_secrets.stored_keys_fail_closed() is True
    monkeypatch.setenv(SECRET_ENV, "1")
    request_secret_tool.enabled.cache_clear()
    assert request_secret_tool.enabled() is True
    request_secret_tool.enabled.cache_clear()
    # An enforced "off" wins over this process's own flag.
    monkeypatch.setenv(SECRET_ENV, "0")
    monkeypatch.setenv("OMNIGENT_FEATURES", "request_secret")
    request_secret_tool.enabled.cache_clear()
    assert request_secret_tool.enabled() is False
    request_secret_tool.enabled.cache_clear()


def test_the_copilot_policy_follows_the_stamp_over_the_host_flag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(ACP_ENV, "0")
    assert acp_setting.resolve(host_flag_on=True) is False
    monkeypatch.delenv(ACP_ENV)
    assert acp_setting.resolve(host_flag_on=True) is True


# the Azure DevOps Server list in the host process


@pytest.fixture
def repository(tmp_path: Path) -> Path:
    """A committed checkout whose origin is a Server remote; no network is used."""
    root = tmp_path / "repo"
    root.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "remote", "add", "origin", HTTPS_REMOTE], cwd=root, check=True)
    identity = ["-c", "user.name=Test", "-c", "user.email=test@example.invalid"]
    subprocess.run(
        ["git", *identity, "commit", "-q", "--allow-empty", "-m", "init"], cwd=root, check=True
    )
    return root


def test_the_host_info_op_reports_a_server_remote_as_azure_devops_once_it_holds_the_list(
    repository: Path,
) -> None:
    from omnigent.runner.pr_resource import pr_info

    # Before the list is held the remote is not Azure DevOps (the GitHub facet may report no
    # provider at all where the gh CLI is missing).
    assert pr_info(str(repository)).get("provider") != "azure_devops"

    state.apply_host_values({"azure_devops_server": ("devops.example.com",)})
    assert ado_config.server_stamp() is not None
    assert pr_info(str(repository))["provider"] == "azure_devops"


def test_the_host_info_op_reads_the_list_kept_from_the_last_start(repository: Path) -> None:
    from omnigent.runner.pr_resource import pr_info

    state.apply_host_values({"azure_devops_server": ("devops.example.com",)})
    state._applied = None  # a fresh host or CLI process reads the state file
    assert pr_info(str(repository))["provider"] == "azure_devops"
