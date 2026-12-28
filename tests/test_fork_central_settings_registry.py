"""Central settings: each setting's precedence, its value rules, pins, and the server view."""

from __future__ import annotations

import dataclasses
import logging
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import pytest

from omnigent._fork.central_settings import registry, state
from omnigent._fork.central_settings.registry import ENFORCED, HOST_DECIDES
from omnigent.server.feature_flags import Feature
from tests._helpers.fork_central_settings import (
    LIST,
    NUMBER,
    TEXT,
    VALUE_CASES,
    ValueCase,
    flagged_settings,
    register_only,
)


@dataclass(frozen=True)
class _StoredRow:
    mode: str
    value: Any


class _FakeStore:
    """Stands in for the database store: rows by name, no caching."""

    def __init__(self, rows: dict[str, _StoredRow] | None = None) -> None:
        self.rows: dict[str, Any] = dict(rows or {})
        self.writes: list[tuple[str, str, Any]] = []

    def read_all(self) -> dict[str, Any]:
        return dict(self.rows)

    cached = read_all

    def write(
        self, name: str, *, mode: str, value: object, actor: str | None, require_admin: bool
    ) -> Any:
        self.writes.append((name, mode, value))
        previous = self.rows.get(name)
        self.rows[name] = _FakeRow(mode, value)
        return previous


@dataclass(frozen=True)
class _FakeRow:
    mode: str
    value: Any
    updated_by: str | None = None
    updated_at: str = ""


@pytest.fixture
def open_registry(monkeypatch: pytest.MonkeyPatch) -> list[registry.CentralSetting]:
    """The registry before its first lookup, with its own list so no test leaks a setting."""
    registered = list(registry._registered)
    monkeypatch.setattr(registry, "_registered", registered)
    monkeypatch.setattr(registry, "_frozen", None)
    return registered


def test_launch_snapshot_closes_registration() -> None:
    from omnigent._fork import server_runner_settings

    assert [item.key for item in server_runner_settings.launch_settings()] == [
        item.name for item in registry.settings()
    ]
    with pytest.raises(RuntimeError, match="already frozen"):
        registry.register(registry.settings()[0])


@pytest.mark.parametrize(
    "lookup",
    [
        lambda: registry.setting_named("acp_policy_all_tools"),
        lambda: registry.effective_value("acp_policy_all_tools", True, None),
    ],
    ids=["setting_named", "effective_value"],
)
def test_a_lookup_closes_registration(open_registry: list[Any], lookup: Any) -> None:
    lookup()
    with pytest.raises(RuntimeError, match="already frozen"):
        registry.register(open_registry[0])


def test_settings_list_in_declared_order_whatever_the_registration_order(
    open_registry: list[Any],
) -> None:
    registry.register(dataclasses.replace(open_registry[0], name="first_by_order", order=1))
    listed = registry.settings()
    assert listed[0].name == "first_by_order"
    assert [setting.order for setting in listed] == sorted(setting.order for setting in listed)
    assert registry.setting_named("first_by_order") is listed[0]


def _all_on(_feature: Feature) -> bool:
    return True


@pytest.fixture(autouse=True)
def clean_state(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> Iterator[None]:
    for name in (
        "OMNIGENT_FEATURES",
        "OMNIGENT_SERVER_OUTBOUND_PRIVACY",
        "OMNIGENT_SERVER_ACP_POLICY_ALL_TOOLS",
        "OMNIGENT_SERVER_AZURE_DEVOPS_SERVER",
        "OMNIGENT_GIT_PROVIDER_AZURE_DEVOPS_HOSTS",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OMNIGENT_DATA_DIR", str(tmp_path / "state"))
    state.configure_server(None)
    state._applied = None
    yield
    state.configure_server(None)
    state._applied = None


# resolve: one precedence rule per setting, checked on its own.


@pytest.mark.parametrize(
    ("name", "central", "local", "expected"),
    [
        # Privacy is stricter-locally: a host may keep privacy on, never turn it off.
        ("outbound_privacy", None, False, False),
        ("outbound_privacy", None, True, True),
        ("outbound_privacy", True, False, True),
        ("outbound_privacy", False, True, True),
        ("outbound_privacy", False, False, False),
        # Fail-closed works the same way.
        ("credentials_fail_closed", True, False, True),
        ("credentials_fail_closed", None, False, False),
        # The Copilot policy takes the enforced value outright.
        ("acp_policy_all_tools", True, False, True),
        ("acp_policy_all_tools", False, True, False),
        ("acp_policy_all_tools", None, True, True),
    ],
)
def test_resolve_bool_settings(
    name: str, central: bool | None, local: bool, expected: bool
) -> None:
    assert registry.effective_value(name, local, central) is expected


@pytest.mark.parametrize(
    ("central", "local", "expected"),
    [
        (None, ("a.example.com",), ("a.example.com",)),
        (("b.example.com",), ("a.example.com",), ("a.example.com", "b.example.com")),
        (("a.example.com",), ("a.example.com",), ("a.example.com",)),
        ((), ("a.example.com",), ("a.example.com",)),
    ],
)
def test_resolve_host_list_is_a_union_when_enforced(
    central: tuple[str, ...] | None, local: tuple[str, ...], expected: tuple[str, ...]
) -> None:
    assert registry.effective_value("azure_devops_server", local, central) == expected


def test_setting_names_are_the_known_settings() -> None:
    assert [setting.name for setting in registry.settings()] == [
        "outbound_privacy",
        "acp_policy_all_tools",
        "azure_devops_server",
        "credentials_fail_closed",
        "claude_auto_compact_window",
        "claude_client_label",
    ]
    assert registry.setting_named("runner_pool") is None


def test_only_outbound_privacy_and_the_host_list_reach_hosts() -> None:
    delivered = {setting.name for setting in registry.settings() if setting.host_delivered}
    assert delivered == {"outbound_privacy", "azure_devops_server"}


# normalize, wire and environment forms


def test_every_registered_default_is_itself_an_allowed_value() -> None:
    for setting in registry.settings():
        assert setting.normalize(setting.default_value) == setting.default_value


@pytest.mark.parametrize("case", VALUE_CASES)
def test_each_type_accepts_and_refuses_values(case: ValueCase) -> None:
    value = case.setting.normalize(case.given)
    assert (list(value) if isinstance(value, tuple) else value) == case.stored
    for refused, message in case.refused:
        with pytest.raises(ValueError, match=f"^{case.setting.name} .*{message}"):
            case.setting.normalize(refused)


@pytest.mark.parametrize("case", VALUE_CASES)
def test_each_type_pins_from_the_config_and_the_environment(
    case: ValueCase, monkeypatch: pytest.MonkeyPatch
) -> None:
    setting = case.setting
    register_only(monkeypatch, setting)
    value = setting.normalize(case.given)
    legacy: dict[str, object] = {"example": {setting.name: case.given}}
    named: dict[str, object] = {
        "central_settings": {setting.name: {"mode": ENFORCED, "value": case.given}}
    }
    for config in (legacy, named):
        assert state.load_pins(config, {})[setting.name].value == value
    pin_env_var = f"OMNIGENT_PIN_{setting.name.upper()}"
    pin = state.load_pins({}, {pin_env_var: case.pin_text})[setting.name]
    assert (pin.mode, pin.value, pin.key) == (ENFORCED, value, pin_env_var)
    with pytest.raises(ValueError, match=setting.name):
        state.load_pins({"central_settings": {setting.name: case.refused[0][0]}}, {})


def test_an_on_off_setting_pins_from_the_environment_as_1_or_0(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    policy = registry.setting_named("acp_policy_all_tools")
    assert policy is not None
    register_only(monkeypatch, dataclasses.replace(policy, pin_env_var="OMNIGENT_PIN_EXAMPLE"))
    for text, value in (("1", True), ("0", False)):
        assert (
            state.load_pins({}, {"OMNIGENT_PIN_EXAMPLE": text})["acp_policy_all_tools"].value
            is value
        )
    with pytest.raises(ValueError, match="acp_policy_all_tools must be 1 or 0"):
        state.load_pins({}, {"OMNIGENT_PIN_EXAMPLE": "yes"})


@pytest.mark.parametrize("text", ["many", "501", "1.5"])
def test_an_invalid_number_pin_stops_the_server(
    text: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    register_only(monkeypatch, NUMBER)
    with pytest.raises(ValueError, match="example_number must be"):
        state.load_pins({}, {"OMNIGENT_PIN_EXAMPLE_NUMBER": text})


@pytest.mark.parametrize("value", [1, "true", None])
def test_bool_setting_rejects_non_booleans(value: object) -> None:
    with pytest.raises(ValueError):
        registry.setting_named("acp_policy_all_tools").normalize(value)  # type: ignore[union-attr]


def test_allowed_values_limit_the_enforced_choice() -> None:
    privacy = registry.setting_named("outbound_privacy")
    assert privacy is not None
    assert privacy.normalize(True) is True
    with pytest.raises(ValueError):
        privacy.normalize(False)


def test_host_list_accepts_a_list_or_a_comma_string() -> None:
    hosts = registry.setting_named("azure_devops_server")
    assert hosts is not None
    assert hosts.normalize(" Dev.example.com , dev.example.com,tools.example.org ") == (
        "dev.example.com",
        "tools.example.org",
    )
    assert hosts.normalize(["A.example.com"]) == ("a.example.com",)
    with pytest.raises(ValueError):
        hosts.normalize(5)


@pytest.mark.parametrize("name", ["acp_policy_all_tools", "outbound_privacy"])
def test_bool_wire_and_environment_round_trip(name: str) -> None:
    setting = registry.setting_named(name)
    assert setting is not None
    assert setting.value_type.to_wire(True) is True
    assert setting.value_type.from_wire(False) is False
    assert setting.value_type.from_wire("yes") is None
    assert setting.value_type.env_text(True) == "1"
    assert setting.value_type.env_text(False) == "0"
    assert setting.value_type.from_env("1") is True
    assert setting.value_type.from_env("0") is False
    assert setting.value_type.from_env("maybe") is None


def test_host_list_wire_is_the_server_stamp_object() -> None:
    hosts = registry.setting_named("azure_devops_server")
    assert hosts is not None
    wire = hosts.value_type.to_wire(("devops.example.com/tfs",))
    assert wire == {"enabled": True, "hosts": ["devops.example.com/tfs"]}
    assert hosts.value_type.from_wire(wire) == ("devops.example.com/tfs",)
    assert hosts.value_type.from_wire({"enabled": False, "hosts": ["a.example.com"]}) is None
    assert hosts.value_type.from_wire("not an object") is None
    assert hosts.value_type.env_text(("devops.example.com/tfs",)) == (
        '{"enabled": true, "hosts": ["devops.example.com/tfs"]}'
    )
    assert hosts.value_type.from_env("garbage") is None


# pins: config and environment


def test_legacy_config_keys_pin_their_settings() -> None:
    pins = state.load_pins(
        {"acp_policy": {"all_tools": True}, "azure_devops": {"server_hosts": ["dev.example.com"]}},
        {},
    )
    assert pins["acp_policy_all_tools"] == state.Pin(
        ENFORCED, True, "Set by the server configuration", "acp_policy.all_tools"
    )
    assert pins["azure_devops_server"].value == ("dev.example.com",)
    assert "outbound_privacy" not in pins


def test_a_null_or_empty_legacy_key_pins_nothing() -> None:
    assert state.load_pins({"acp_policy": {"all_tools": None}}, {}) == {}
    assert state.load_pins({"azure_devops": {"server_hosts": []}}, {}) == {}


def test_the_environment_host_list_wins_over_the_config_key() -> None:
    pins = state.load_pins(
        {"azure_devops": {"server_hosts": ["config.example.com"]}},
        {"OMNIGENT_GIT_PROVIDER_AZURE_DEVOPS_HOSTS": "env.example.com"},
    )
    assert pins["azure_devops_server"].value == ("env.example.com",)
    assert pins["azure_devops_server"].reason == (
        "Set by the server environment (OMNIGENT_GIT_PROVIDER_AZURE_DEVOPS_HOSTS)."
    )


def test_a_blank_environment_host_list_falls_back_to_the_config_key() -> None:
    pins = state.load_pins(
        {"azure_devops": {"server_hosts": ["config.example.com"]}},
        {"OMNIGENT_GIT_PROVIDER_AZURE_DEVOPS_HOSTS": "  "},
    )
    assert pins["azure_devops_server"].value == ("config.example.com",)


def test_new_style_pin_can_fix_host_decides_or_enforce_a_value() -> None:
    pins = state.load_pins(
        {
            "central_settings": {
                "outbound_privacy": True,
                "azure_devops_server": {"mode": HOST_DECIDES},
                # A host_decides pin ignores its value, even one enforced mode would refuse.
                "acp_policy_all_tools": {"mode": HOST_DECIDES, "value": "yes"},
            }
        },
        {},
    )
    assert pins["outbound_privacy"].mode == ENFORCED
    assert pins["azure_devops_server"] == state.Pin(
        HOST_DECIDES,
        None,
        "Set by the server configuration",
        "central_settings.azure_devops_server",
    )
    assert pins["acp_policy_all_tools"].value is None


@pytest.mark.parametrize(
    "config",
    [
        {"acp_policy": {"all_tools": "yes"}},
        {"central_settings": "oops"},
        {"central_settings": {"outbound_privacy": False}},
        {"central_settings": {"acp_policy_all_tools": {"mode": "elsewhere"}}},
        {"central_settings": {"acp_policy_all_tools": {"mode": ENFORCED}}},
        {"central_settings": {"acp_policy_all_tools": True}, "acp_policy": {"all_tools": True}},
    ],
)
def test_invalid_pins_raise_so_the_server_does_not_start(config: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        state.load_pins(config, {})


# the server view


def _view(
    *,
    store: Any | None = None,
    flags: Any = _all_on,
    config: dict[str, object] | None = None,
    environ: dict[str, str] | None = None,
) -> state.CentralSettings:
    return state.build_central_settings(
        config=config or {},
        environ=environ or {},
        store=store,
        feature_enabled=flags,
    )


def test_the_store_value_is_enforced_only_when_the_mode_says_so() -> None:
    store = _FakeStore(
        {
            "acp_policy_all_tools": _FakeRow(ENFORCED, True),
            "azure_devops_server": _FakeRow(HOST_DECIDES, ["dev.example.com"]),
        }
    )
    central = _view(store=store)
    assert central.enforced_value("acp_policy_all_tools") is True
    assert central.enforced_value("azure_devops_server") is None
    assert central.enforced_value("credentials_fail_closed") is None


def test_a_pin_beats_the_stored_value() -> None:
    store = _FakeStore({"acp_policy_all_tools": _FakeRow(ENFORCED, False)})
    central = _view(store=store, config={"acp_policy": {"all_tools": True}})
    assert central.enforced_value("acp_policy_all_tools") is True


def test_nothing_is_enforced_while_the_feature_is_off(monkeypatch: pytest.MonkeyPatch) -> None:
    register_only(monkeypatch, *flagged_settings())
    store = _FakeStore({"acp_policy_all_tools": _FakeRow(ENFORCED, True)})
    central = _view(store=store, flags=lambda feature: False)
    assert central.enforced_value("acp_policy_all_tools") is None
    assert central.any_enabled() is False
    assert central.host_values() == {}


def test_a_setting_without_a_feature_is_live_with_every_flag_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    register_only(monkeypatch, NUMBER, TEXT, LIST)
    central = _view(
        store=_FakeStore({"example_number": _FakeRow(ENFORCED, 0)}),
        flags=lambda feature: False,
        config={"example": {"example_text": "cli"}},
    )
    assert central.any_enabled() is True
    assert central.host_values() == {"example_number": 0, "example_text": "cli"}
    assert central.current(LIST) == (HOST_DECIDES, (), None)


def test_host_values_hold_only_the_enforced_host_delivered_settings() -> None:
    store = _FakeStore(
        {
            "outbound_privacy": _FakeRow(ENFORCED, True),
            "acp_policy_all_tools": _FakeRow(ENFORCED, True),
            "azure_devops_server": _FakeRow(ENFORCED, ["devops.example.com/tfs"]),
        }
    )
    assert _view(store=store).host_values() == {
        "outbound_privacy": True,
        "azure_devops_server": ["devops.example.com/tfs"],
    }


def test_current_reports_the_pin_and_the_default_when_nothing_is_stored() -> None:
    central = _view(store=_FakeStore(), config={"central_settings": {"outbound_privacy": True}})
    privacy = registry.setting_named("outbound_privacy")
    hosts = registry.setting_named("azure_devops_server")
    assert privacy is not None and hosts is not None
    mode, value, pin = central.current(privacy)
    assert (mode, value) == (ENFORCED, True)
    assert pin is not None
    assert central.current(hosts) == (HOST_DECIDES, (), None)


def test_set_value_stores_normalized_and_logs_the_change(caplog: pytest.LogCaptureFixture) -> None:
    store = _FakeStore()
    central = _view(store=store)
    with caplog.at_level(logging.INFO, logger="omnigent._fork.central_settings.state"):
        central.set_value(
            "azure_devops_server",
            mode=ENFORCED,
            value=" Dev.example.com,dev.example.com ",
            actor="admin-1",
            require_admin=True,
        )
    assert store.writes == [("azure_devops_server", ENFORCED, ["dev.example.com"])]
    assert any(
        "central setting azure_devops_server changed by admin-1" in record.getMessage()
        for record in caplog.records
    )


@pytest.mark.parametrize(
    ("kwargs", "error"),
    [
        ({"name": "runner_pool", "mode": ENFORCED, "value": True}, state.UnknownSettingError),
        ({"name": "outbound_privacy", "mode": "maybe", "value": True}, state.InvalidSettingError),
        (
            {"name": "outbound_privacy", "mode": ENFORCED, "value": False},
            state.InvalidSettingError,
        ),
        (
            {"name": "acp_policy_all_tools", "mode": ENFORCED, "value": "on"},
            state.InvalidSettingError,
        ),
    ],
)
def test_set_value_rejects_unknown_modes_and_values(
    kwargs: dict[str, Any], error: type[Exception]
) -> None:
    central = _view(store=_FakeStore())
    with pytest.raises(error):
        central.set_value(
            kwargs["name"],
            mode=kwargs["mode"],
            value=kwargs["value"],
            actor=None,
            require_admin=False,
        )


def test_set_value_refuses_a_pinned_setting() -> None:
    central = _view(store=_FakeStore(), config={"acp_policy": {"all_tools": True}})
    with pytest.raises(state.PinnedSettingError, match=r"acp_policy\.all_tools"):
        central.set_value(
            "acp_policy_all_tools", mode=HOST_DECIDES, value=False, actor=None, require_admin=False
        )


def test_set_value_without_a_database_says_so() -> None:
    central = _view(store=None)
    with pytest.raises(state.StoreUnavailableError):
        central.set_value(
            "acp_policy_all_tools", mode=ENFORCED, value=True, actor=None, require_admin=False
        )


def test_a_pin_with_the_feature_off_is_warned_about(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger="omnigent._fork.central_settings.state"):
        _view(flags=lambda feature: False, config={"acp_policy": {"all_tools": True}})
    assert "pinned but its feature acp_policy_all_tools is off" in caplog.text


# what a process applies


def test_the_server_view_decides_in_the_server_process() -> None:
    _view(store=_FakeStore({"acp_policy_all_tools": _FakeRow(ENFORCED, True)}))
    assert state.central_value("acp_policy_all_tools") is True


def test_a_runner_reads_its_launch_stamp() -> None:
    environ = {"OMNIGENT_SERVER_ACP_POLICY_ALL_TOOLS": "0"}
    assert state.central_value("acp_policy_all_tools", environ) is False
    assert state.central_value("acp_policy_all_tools", {}) is None


def test_a_host_keeps_the_values_it_applied_for_the_next_start() -> None:
    state.apply_host_values({"outbound_privacy": True, "acp_policy_all_tools": True})
    assert state.applied_values() == {"outbound_privacy": True}
    state._applied = None  # a fresh process reads the state file
    assert state.central_value("outbound_privacy") is True
    assert state.central_value("acp_policy_all_tools") is None


def test_an_unreadable_state_file_applies_nothing(tmp_path: Any) -> None:
    path = tmp_path / "state" / state.APPLIED_FILE_NAME
    path.parent.mkdir(parents=True)
    path.write_text("{not json", encoding="utf-8")
    assert state.central_value("outbound_privacy") is None


def test_an_invalid_kept_value_is_skipped(tmp_path: Any) -> None:
    path = tmp_path / "state" / state.APPLIED_FILE_NAME
    path.parent.mkdir(parents=True)
    path.write_text(
        '{"settings": {"outbound_privacy": false, "azure_devops_server": ["a.example.com"]}}'
    )
    assert state.applied_values() == {"azure_devops_server": ("a.example.com",)}
