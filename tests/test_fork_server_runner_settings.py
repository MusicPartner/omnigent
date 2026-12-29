"""Server settings carried on the launch-runner frame into the runner's environment."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest
from starlette.requests import HTTPConnection

from omnigent._fork import patches, server_app
from omnigent._fork import server_runner_settings as settings
from omnigent._fork.central_settings import registry, state
from omnigent.git_providers import azure_devops_server_config as ado_config
from omnigent.host.connect import _build_runner_env
from omnigent.host.frames import (
    HARNESS_NOT_CONFIGURED_ERROR_CODE,
    HOST_CAPABILITIES,
    HostHelloFrame,
    HostLaunchRunnerFrame,
    decode_host_frame,
    encode_host_frame,
)
from omnigent.inner import acp_policy_server_setting as acp_setting
from omnigent.server import fork_acp_policy_host_gate as host_gate
from omnigent.server.auth import UnifiedAuthProvider
from omnigent.server.host_registry import HostRegistry
from omnigent.stores import central_settings_store
from omnigent.stores.central_settings_store import CentralSettingsStore
from tests._helpers.statements import recorded_statements

ADO_ENV = ado_config.STAMP_ENV_VAR
ACP_ENV = acp_setting.STAMP_ENV_VAR


@pytest.fixture(autouse=True)
def clean_state() -> Iterator[None]:
    state.configure_server(None)
    settings._pending.clear()
    yield
    state.configure_server(None)
    settings._pending.clear()


def _serve(*, acp: bool | None = None, hosts: tuple[str, ...] | None = None) -> None:
    """Make this server enforce the given values, pinned by its config, with every feature on."""
    config: dict[str, object] = {}
    if acp is not None:
        config["acp_policy"] = {"all_tools": acp}
    if hosts is not None:
        config["azure_devops"] = {"server_hosts": list(hosts)}
    state.build_central_settings(
        config=config, environ={}, store=None, feature_enabled=lambda feature: True
    )


def _configure_both() -> None:
    _serve(acp=True, hosts=("devops.example.com/tfs",))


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
    assert json.loads(env[ADO_ENV]) == {"enabled": True, "hosts": ["devops.example.com/tfs"]}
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
    _serve(acp=False)
    decode_host_frame(encode_host_frame(_frame("tok")))
    assert _runner_env("tok")[ACP_ENV] == "0"


def test_present_payload_keys_are_kept() -> None:
    _serve(acp=True)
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
    _serve(acp=True)
    for index in range(200):
        decode_host_frame(encode_host_frame(_frame(f"tok-{index}")))
    assert _runner_env("tok-0")[ACP_ENV] == "1"


def test_host_advertises_the_capability() -> None:
    assert "azure_devops_server_config" in HOST_CAPABILITIES
    assert acp_setting.CAP_HOST_SETTING in HOST_CAPABILITIES


def _send_launch(
    harness: str | None, capabilities: list[str]
) -> tuple[list[str], dict[str, object] | None]:
    """Send a launch frame through the gate; return what reached the host and the result."""
    sent: list[str] = []
    loop = asyncio.new_event_loop()
    future: asyncio.Future[dict[str, object]] = loop.create_future()
    conn = SimpleNamespace(
        host_id="host_old",
        hello=SimpleNamespace(capabilities=capabilities),
        pending_launches={"req_1": future},
    )
    send_text = host_gate.wrap_send_text(lambda registry, conn, data: sent.append(data))
    frame = HostLaunchRunnerFrame(
        request_id="req_1", binding_token="t", workspace="/w", harness=harness
    )
    send_text(None, conn, encode_host_frame(frame))
    result = future.result() if future.done() else None
    loop.close()
    return sent, result


def test_registry_send_text_is_gated() -> None:
    assert hasattr(HostRegistry.send_text, patches._ORIGINAL_ATTR)


@pytest.mark.parametrize("harness", ["acp", "acp:copilot-cli"])
def test_acp_launch_to_a_host_without_the_capability_is_refused(harness: str) -> None:
    _serve(acp=True)
    sent, result = _send_launch(harness, ["azure_devops_server_config"])
    assert sent == []
    assert result is not None
    assert result["error_code"] == HARNESS_NOT_CONFIGURED_ERROR_CODE
    assert "Update Omnigent there" in str(result["error"])


@pytest.mark.parametrize(
    ("server_value", "harness", "capabilities"),
    [
        (True, "acp:copilot-cli", [acp_setting.CAP_HOST_SETTING]),
        (True, "claude-sdk", []),
        (True, None, []),
        (False, "acp:copilot-cli", []),
        (None, "acp:copilot-cli", []),
    ],
)
def test_other_launches_reach_the_host(
    server_value: bool | None, harness: str | None, capabilities: list[str]
) -> None:
    _serve(acp=server_value)
    sent, result = _send_launch(harness, capabilities)
    assert len(sent) == 1
    assert result is None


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


WINDOW = "claude_auto_compact_window"


@pytest.fixture
def database(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    """A database whose central settings rows are stale as soon as they are read."""
    monkeypatch.setattr(central_settings_store, "CACHE_SECONDS", 0.0)
    return f"sqlite:///{tmp_path / 'central.db'}"


def _server(database: str, *, flags: bool = True) -> state.CentralSettings:
    """This server's central settings as app start builds them."""
    return server_app.prepare(
        {},
        SimpleNamespace(enabled=lambda feature: flags),  # type: ignore[arg-type]
        SimpleNamespace(storage_location=database),  # type: ignore[arg-type]
        {},
    ).central_settings


def _write(store: CentralSettingsStore, name: str, mode: str, value: object) -> None:
    store.write(name, mode=mode, value=value, actor=None, require_admin=False)


async def _launch() -> dict[str, object]:
    """One launch as each server launch path runs it: admit, then encode on the event loop."""
    conn = SimpleNamespace(hello=HostHelloFrame("0.1.0", 1, "example"))
    await HostRegistry().admit_launch(conn, "conv_1")  # type: ignore[arg-type]
    return json.loads(encode_host_frame(_frame()))


async def test_launches_share_one_query_until_the_cache_time_has_passed(
    database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _server(database)._store
    assert store is not None
    store._cached.clear()  # the server read the rows when it started
    monkeypatch.setattr(central_settings_store, "CACHE_SECONDS", 30.0)
    with recorded_statements(database) as statements:
        for _ in range(3):
            assert WINDOW not in await _launch()
    assert sum("SELECT" in statement for statement in statements) == 1


async def test_a_launch_never_reads_the_database_on_the_event_loop(
    database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(CentralSettingsStore(database), "acp_policy_all_tools", registry.ENFORCED, True)
    _server(database)
    on_loop: list[bool] = []
    load = CentralSettingsStore._load

    def recording_load(store: CentralSettingsStore) -> object:
        on_loop.append(asyncio._get_running_loop() is not None)
        return load(store)

    monkeypatch.setattr(CentralSettingsStore, "_load", recording_load)
    payload = await _launch()
    host_gate.wrap_send_text(lambda *_: None)(
        None,
        SimpleNamespace(host_id="h", hello=SimpleNamespace(capabilities=[])),
        json.dumps(payload),
    )
    assert payload["acp_policy_all_tools"] is True
    assert on_loop == [False]


async def test_enforcement_reaches_and_leaves_launches_without_a_restart(database: str) -> None:
    central = _server(database)
    assert WINDOW not in await _launch()
    for mode, value, sent in (
        (registry.ENFORCED, 250000, 250000),
        (registry.HOST_DECIDES, 250000, None),
        (registry.ENFORCED, 300000, 300000),
    ):
        central.set_value(WINDOW, mode=mode, value=value, actor=None, require_admin=False)
        assert (await _launch()).get(WINDOW) == sent
    # Another server process's change is read once the cache time has passed.
    other = CentralSettingsStore(database)
    _write(other, WINDOW, registry.HOST_DECIDES, 300000)
    assert WINDOW not in await _launch()
    _write(other, WINDOW, registry.ENFORCED, 350000)
    assert (await _launch())[WINDOW] == 350000


async def test_a_save_whose_read_back_failed_still_reaches_the_next_launch(
    database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    central = _server(database)
    monkeypatch.setattr(central_settings_store, "CACHE_SECONDS", 30.0)
    assert WINDOW not in await _launch()

    def locked(store: CentralSettingsStore) -> object:
        raise OSError("database is locked")

    with monkeypatch.context() as failing:
        failing.setattr(CentralSettingsStore, "_load", locked)
        with pytest.raises(OSError, match="locked"):
            central.set_value(
                WINDOW, mode=registry.ENFORCED, value=250000, actor=None, require_admin=False
            )
    assert (await _launch())[WINDOW] == 250000


async def test_a_first_read_overtaken_by_a_save_still_reaches_the_launch(
    database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = CentralSettingsStore(database)
    _write(store, WINDOW, registry.ENFORCED, 250000)
    load = store._load

    def overtaken_load() -> object:
        rows = load()
        monkeypatch.setattr(store, "_load", load)
        _write(store, "acp_policy_all_tools", registry.ENFORCED, True)
        return rows

    monkeypatch.setattr(store, "_load", overtaken_load)
    store.read_all()
    assert WINDOW in (store.cached() or {})
    assert "acp_policy_all_tools" in store.read_all()


def test_a_read_overtaken_by_a_write_does_not_bring_back_the_old_rows(
    database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = CentralSettingsStore(database)
    load = store._load

    def overtaken_load() -> object:
        rows = load()
        monkeypatch.setattr(store, "_load", load)
        _write(store, WINDOW, registry.ENFORCED, 250000)
        store.read_all()
        return rows

    monkeypatch.setattr(store, "_load", overtaken_load)
    store.read_all()
    assert WINDOW in (store.cached() or {})


def test_a_sign_in_cannot_use_the_owner_id_of_the_central_settings() -> None:
    from omnigent.server.routes import auth as sign_in

    owner = central_settings_store.CENTRAL_SETTINGS_OWNER
    assert owner == settings.CENTRAL_SETTINGS_OWNER_ID
    provider = UnifiedAuthProvider("header", local_single_user=False, header_name="x-test-user")
    headers = [(b"x-test-user", owner.encode())]
    assert provider.get_user_id(HTTPConnection({"type": "http", "headers": headers})) is None
    assert owner in sign_in._RESERVED_USERS
