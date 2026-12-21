"""Azure DevOps Server hosts a process applies: its own config, the stamp, and the kept list."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from omnigent._fork.azure_devops_settings import CAP_AZURE_DEVOPS_SERVER
from omnigent._fork.central_settings import state
from omnigent._fork.server_runner_settings import advertise_capability
from omnigent.git_providers import azure_devops_server_config as config
from omnigent.server.feature_flags import Feature


@pytest.fixture(autouse=True)
def clean_state(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    for name in (config.STAMP_ENV_VAR, config.HOSTS_ENV_VAR, "OMNIGENT_FEATURES"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OMNIGENT_DATA_DIR", str(tmp_path / "state"))
    state.configure_server(None)
    state._applied = None
    yield
    state.configure_server(None)
    state._applied = None


def test_split_entries_reads_lists_and_comma_strings() -> None:
    assert config.split_entries(" A.example.com/tfs, b.example.org:8443@7.0 ,,") == (
        "a.example.com/tfs",
        "b.example.org:8443@7.0",
    )
    assert config.split_entries(["A.example.com", "a.example.com", 7, " "]) == ("a.example.com",)
    assert config.split_entries(None) == ()
    assert config.split_entries({"a": 1}) == ()


def test_the_runner_reads_the_list_the_server_stamped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(config.STAMP_ENV_VAR, '{"enabled": true, "hosts": ["b.example.com"]}')
    assert config.server_stamp() == config.ServerStamp(True, ("b.example.com",))
    monkeypatch.setenv(config.STAMP_ENV_VAR, "not json")
    assert config.server_stamp() is None


def test_the_server_reads_its_enforced_list_and_ignores_a_disabled_feature() -> None:
    def build(on: bool) -> None:
        state.build_central_settings(
            config={"azure_devops": {"server_hosts": ["devops.example.com/tfs"]}},
            environ={},
            store=None,
            feature_enabled=lambda feature: on and feature is Feature.AZURE_DEVOPS_SERVER,
        )

    build(True)
    assert config.server_stamp() == config.ServerStamp(True, ("devops.example.com/tfs",))
    build(False)
    assert config.server_stamp() is None


def test_a_host_process_applies_the_list_it_was_sent_and_keeps_it() -> None:
    state.apply_host_values({"azure_devops_server": ("devops.example.com/tfs",)})
    assert config.server_stamp() == config.ServerStamp(True, ("devops.example.com/tfs",))
    state._applied = None  # the next host or CLI start reads the kept file
    assert config.server_stamp() == config.ServerStamp(True, ("devops.example.com/tfs",))


def test_hosts_advertise_the_capability_that_marks_them_as_stamping_the_list() -> None:
    assert CAP_AZURE_DEVOPS_SERVER in advertise_capability([])
