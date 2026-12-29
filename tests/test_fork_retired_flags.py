"""A server or host whose settings still name something the fork removed starts."""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from omnigent._fork import server_runner_settings
from omnigent._fork.central_settings import host, registry, state
from omnigent._fork.features_command import RETIRED_FLAGS
from omnigent.server.feature_flags import FEATURES_ENV_VAR, Feature, resolve_feature_flags
from omnigent.stores.central_settings_store import CentralSettingsStore

# Central settings the fork removed; a database or a server config may still hold them.
REMOVED_SETTINGS = ["credentials_fail_closed", "request_secret"]


@pytest.mark.parametrize("prefix", ["", "-"])
def test_a_removed_flag_is_ignored_with_a_warning(
    prefix: str, caplog: pytest.LogCaptureFixture
) -> None:
    named = ",".join(f"{prefix}{name}" for name in sorted(RETIRED_FLAGS))
    with caplog.at_level(logging.WARNING):
        flags = resolve_feature_flags({FEATURES_ENV_VAR: f"{named},runner_pool"})
    assert flags.enabled(Feature.RUNNER_POOL)
    assert all(f"{prefix}{name} has been retired" in caplog.text for name in RETIRED_FLAGS)


@pytest.mark.parametrize(("prefix", "on"), [("", True), ("-", False)])
def test_a_server_starts_with_the_whole_line_of_an_earlier_release(prefix: str, on: bool) -> None:
    names = (
        "connection_attribution_headers",
        "credentials_fail_closed",
        "request_secret",
        "unattended_sessions",
        "project_connections",
        "acp_policy_all_tools",
        "azure_devops_server",
        "outbound_privacy",
        "runner_pool",
    )
    flags = resolve_feature_flags({FEATURES_ENV_VAR: ",".join(prefix + name for name in names)})
    assert flags.enabled(Feature.OUTBOUND_PRIVACY) is flags.enabled(Feature.RUNNER_POOL) is on


def test_a_misspelled_flag_still_stops_the_start() -> None:
    with pytest.raises(ValueError, match="no_such_flag"):
        resolve_feature_flags({FEATURES_ENV_VAR: "no_such_flag"})


def test_no_removed_flag_is_still_defined() -> None:
    assert RETIRED_FLAGS.isdisjoint(feature.value for feature in Feature)


@pytest.fixture
def no_server_view(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """A process with its own state directory and no server view, before and after the test."""
    monkeypatch.setenv("OMNIGENT_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("RUNNER_SERVER_URL", raising=False)
    monkeypatch.setattr(state, "_server", None)
    monkeypatch.setattr(state, "_applied", None)
    monkeypatch.setattr(state, "_server_address", None)
    return tmp_path


@pytest.mark.parametrize("name", REMOVED_SETTINGS)
def test_a_server_starts_with_a_stored_and_a_pinned_value_of_a_removed_setting(
    name: str, no_server_view: Path, db_uri: str
) -> None:
    store = CentralSettingsStore(db_uri)
    store.write(name, mode="enforced", value=True, actor=None, require_admin=False)
    central = state.build_central_settings(
        config={"central_settings": {name: {"mode": "enforced", "value": True}}},
        environ={},
        store=store,
        feature_enabled=lambda _feature: True,
    )
    assert registry.setting_named(name) is None
    assert central.enforced_value(name) is None
    assert central.host_values() == {}
    payload: dict[str, object] = {"kind": "host.launch_runner"}
    server_runner_settings.add_to_launch_payload(payload)
    assert payload == {"kind": "host.launch_runner"}


@pytest.mark.parametrize("name", REMOVED_SETTINGS)
def test_a_host_ignores_a_removed_setting_it_kept_or_is_sent(
    name: str, no_server_view: Path
) -> None:
    kept = {"settings": {name: True, "outbound_privacy": True}}
    (no_server_view / state.APPLIED_FILE_NAME).write_text(json.dumps(kept), encoding="utf-8")
    assert state.applied_values() == {"outbound_privacy": True}
    # A server of an earlier release still sends it.
    host.apply_frame_text(json.dumps({"kind": host.HOST_FRAME_KIND, **kept}))
    assert state.applied_values() == {"outbound_privacy": True}
