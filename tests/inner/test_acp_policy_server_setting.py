"""The Copilot CLI all-tools policy follows the server's enforced value."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from omnigent._fork.central_settings import state
from omnigent.inner import acp_policy_server_setting as setting

STAMP = setting.STAMP_ENV_VAR


@pytest.fixture(autouse=True)
def clean_state(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.delenv(STAMP, raising=False)
    state.configure_server(None)
    yield
    state.configure_server(None)


def test_the_runner_environment_carries_the_server_value_only_when_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert setting.stamped_value() is None
    monkeypatch.setenv(STAMP, "1")
    assert setting.stamped_value() is True
    monkeypatch.setenv(STAMP, "0")
    assert setting.stamped_value() is False


def test_the_enforced_server_value_reaches_the_runner_stamp_through_the_server_view() -> None:
    state.build_central_settings(
        config={"acp_policy": {"all_tools": True}},
        environ={},
        store=None,
        feature_enabled=lambda _feature: False,
    )
    assert state.central_value(setting.SETTING_NAME) is True
    assert setting.CAP_HOST_SETTING == "acp_policy_all_tools_setting"
