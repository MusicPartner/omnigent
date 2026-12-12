"""The Copilot CLI all-tools policy: the server's enforced value beats the host flag."""

from __future__ import annotations

import logging
from collections.abc import Iterator

import pytest

from omnigent._fork.central_settings import state
from omnigent.inner import acp_policy_server_setting as setting

STAMP = setting.STAMP_ENV_VAR


@pytest.fixture(autouse=True)
def clean_state(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.delenv(STAMP, raising=False)
    monkeypatch.delenv("OMNIGENT_FEATURES", raising=False)
    state.configure_server(None)
    setting._logged_source = None
    yield
    state.configure_server(None)
    setting._logged_source = None


def test_the_stamp_is_one_or_zero() -> None:
    assert setting.stamp_value(True) == "1"
    assert setting.stamp_value(False) == "0"


def test_the_runner_environment_carries_the_server_value_only_when_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert setting.stamped_value() is None
    monkeypatch.setenv(STAMP, "1")
    assert setting.stamped_value() is True
    monkeypatch.setenv(STAMP, "0")
    assert setting.stamped_value() is False


def test_server_value_beats_the_host_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(STAMP, "0")
    assert setting.resolve(host_flag_on=True) is False
    monkeypatch.setenv(STAMP, "1")
    assert setting.resolve(host_flag_on=False) is True


@pytest.mark.parametrize(
    ("features", "expected"),
    [("acp_policy_all_tools", True), ("", False)],
)
def test_without_a_server_value_the_host_flag_decides(
    monkeypatch: pytest.MonkeyPatch, features: str, expected: bool
) -> None:
    monkeypatch.setenv("OMNIGENT_FEATURES", features)
    assert setting.resolve(host_flag_on=bool(features)) is expected


def test_the_deciding_source_is_logged_once(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv(STAMP, "1")
    with caplog.at_level(logging.INFO):
        setting.resolve(host_flag_on=False)
        setting.resolve(host_flag_on=False)
    messages = [r.getMessage() for r in caplog.records if "copilot policy hook" in r.getMessage()]
    assert messages == ["copilot policy hook: server decides (all tool calls to policies: True)"]


def test_the_enforced_server_value_reaches_the_runner_stamp_through_the_server_view() -> None:
    state.build_central_settings(
        config={"acp_policy": {"all_tools": True}},
        environ={},
        store=None,
        feature_enabled=lambda feature: feature.value == "acp_policy_all_tools",
    )
    assert state.central_value(setting.SETTING_NAME) is True
    assert setting.CAP_HOST_SETTING == "acp_policy_all_tools_setting"
