"""Tests for ``omni features`` (fork): listing, validation and the environment write."""

from __future__ import annotations

import json
import os
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from omnigent import features_cli
from omnigent.server.feature_flags import FEATURES_ENV_VAR


class FakeKey:
    def __enter__(self) -> FakeKey:
        return self

    def __exit__(self, *_exc: object) -> None:
        return None


def fake_winreg(store: dict[str, str]) -> SimpleNamespace:
    """A minimal ``winreg`` over *store* standing in for HKCU\\Environment."""

    def query(_key: FakeKey, name: str) -> tuple[str, int]:
        if name not in store:
            raise FileNotFoundError(name)
        return store[name], 1

    def set_value(_key: FakeKey, name: str, _reserved: int, _kind: int, value: str) -> None:
        store[name] = value

    def delete(_key: FakeKey, name: str) -> None:
        if name not in store:
            raise FileNotFoundError(name)
        del store[name]

    return SimpleNamespace(
        HKEY_CURRENT_USER=object(),
        KEY_SET_VALUE=2,
        REG_SZ=1,
        OpenKey=lambda *_args: FakeKey(),
        QueryValueEx=query,
        SetValueEx=set_value,
        DeleteValue=delete,
    )


@pytest.fixture(autouse=True)
def host_uses_process_value(monkeypatch: pytest.MonkeyPatch) -> None:
    """A running host that carries this shell's value, so the listing never reads the registry."""
    monkeypatch.setattr(
        features_cli,
        "find_running_host",
        lambda: features_cli.RunningHost(1, os.environ.get(FEATURES_ENV_VAR, "")),
    )


@pytest.fixture
def windows_store(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    store: dict[str, str] = {}
    broadcasts: list[bool] = []
    monkeypatch.setattr(features_cli, "IS_WINDOWS", True)
    monkeypatch.setattr(features_cli, "_load_winreg", lambda: fake_winreg(store))
    monkeypatch.setattr(features_cli, "broadcast_environment_change", lambda: broadcasts.append(1))
    monkeypatch.delenv(FEATURES_ENV_VAR, raising=False)
    return store


def invoke(*args: str):
    return CliRunner().invoke(features_cli.features_command, list(args))


def test_listing_reports_owner_default_source_and_runner_effect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(features_cli, "IS_WINDOWS", False)
    monkeypatch.setenv(FEATURES_ENV_VAR, "runner_pool,-claude_osc_status")
    rows = {
        row.definition.feature.value: row
        for row in features_cli.build_rows("runner_pool,-claude_osc_status", None)
    }
    assert rows["runner_pool"].effective is True
    assert rows["runner_pool"].sources == ("process environment",)
    assert rows["claude_osc_status"].effective is False
    assert rows["acp_policy_all_tools"].effective is False
    assert rows["usage_page"].effective is None  # web-owned: no host effect

    payload = json.loads(invoke("--json").output)
    names = {flag["name"]: flag for flag in payload["flags"]}
    assert names["runner_pool"]["owner"] == "runner"
    assert names["runner_pool"]["effective_for_runners"] is True
    assert payload["unknown_names"] == []


def test_process_value_wins_over_user_value_for_effective() -> None:
    rows = {
        row.definition.feature.value: row
        for row in features_cli.build_rows("-runner_pool", "runner_pool")
    }
    assert rows["runner_pool"].effective is False
    assert rows["runner_pool"].sources == ("process environment", "Windows user environment")


def test_listing_flags_unknown_stored_name_without_failing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(features_cli, "IS_WINDOWS", False)
    monkeypatch.setenv(FEATURES_ENV_VAR, "runner_pool,from_a_newer_build")
    payload = json.loads(invoke("--json").output)
    assert payload["unknown_names"] == ["from_a_newer_build"]
    runner_pool = next(flag for flag in payload["flags"] if flag["name"] == "runner_pool")
    assert runner_pool["effective_for_runners"] is True


def test_set_rejects_unknown_name_and_lists_runner_flags(windows_store: dict[str, str]) -> None:
    result = invoke("set", "runner_pool,typo_flag")
    assert result.exit_code != 0
    assert "typo_flag" in result.output
    assert "acp_policy_all_tools" in result.output
    assert FEATURES_ENV_VAR not in windows_store


def test_set_keeps_disable_and_replaces_prior_entry(windows_store: dict[str, str]) -> None:
    windows_store[FEATURES_ENV_VAR] = "runner_pool,usage_page"
    result = invoke("set", "-runner_pool,acp_policy_all_tools")
    assert result.exit_code == 0, result.output
    assert windows_store[FEATURES_ENV_VAR] == "usage_page,-runner_pool,acp_policy_all_tools"
    assert "Restart the host" in result.output


def test_set_warns_for_server_owned_flag_but_writes(windows_store: dict[str, str]) -> None:
    result = invoke("set", "--json", "workflows")
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert windows_store[FEATURES_ENV_VAR] == "workflows"
    assert payload["target"] == "windows-user-environment"
    assert payload["restart_required"] is True
    assert "owned by the server" in payload["warnings"][0]


def test_unset_removes_both_forms_and_deletes_empty_variable(
    windows_store: dict[str, str],
) -> None:
    windows_store[FEATURES_ENV_VAR] = "runner_pool,-acp_policy_all_tools"
    assert invoke("unset", "-runner_pool,acp_policy_all_tools").exit_code == 0
    assert FEATURES_ENV_VAR not in windows_store


def test_unset_can_remove_a_stale_name_this_version_does_not_know(
    windows_store: dict[str, str],
) -> None:
    windows_store[FEATURES_ENV_VAR] = "runner_pool,from_a_newer_build"
    assert invoke("unset", "other_typo").exit_code != 0
    assert invoke("unset", "from_a_newer_build").exit_code == 0
    assert windows_store[FEATURES_ENV_VAR] == "runner_pool"


def test_non_windows_prints_export_line_and_writes_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(features_cli, "IS_WINDOWS", False)
    monkeypatch.setenv(FEATURES_ENV_VAR, "usage_page")
    monkeypatch.setattr(
        features_cli,
        "write_user_environment_value",
        lambda _value: pytest.fail("must not write the Windows environment"),
    )
    result = invoke("set", "runner_pool")
    assert result.exit_code == 0, result.output
    assert f'export {FEATURES_ENV_VAR}="usage_page,runner_pool"' in result.output

    unset = invoke("unset", "usage_page,runner_pool")
    assert f"unset {FEATURES_ENV_VAR}" in unset.output


def test_write_user_environment_value_sets_deletes_and_broadcasts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store: dict[str, str] = {}
    broadcasts: list[int] = []
    monkeypatch.setattr(features_cli, "_load_winreg", lambda: fake_winreg(store))
    monkeypatch.setattr(features_cli, "broadcast_environment_change", lambda: broadcasts.append(1))
    features_cli.write_user_environment_value("runner_pool")
    assert store == {FEATURES_ENV_VAR: "runner_pool"}
    features_cli.write_user_environment_value("")
    features_cli.write_user_environment_value("")  # deleting a missing value is fine
    assert store == {}
    assert len(broadcasts) == 3
