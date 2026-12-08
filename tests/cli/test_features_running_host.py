"""Tests for the running-host view of ``omni features`` and the host start-up fallback (fork)."""

from __future__ import annotations

import json
from types import SimpleNamespace

import click
import pytest
from click.testing import CliRunner

from omnigent import features_cli
from omnigent.host import windows_saved_flags
from omnigent.server.feature_flags import FEATURES_ENV_VAR


def _list_flags(*args: str) -> click.testing.Result:
    return CliRunner().invoke(features_cli.features_command, list(args))


@pytest.fixture
def saved_user_value(monkeypatch: pytest.MonkeyPatch) -> dict[str, str | None]:
    """Control the saved user value; the process starts without OMNIGENT_FEATURES."""
    state: dict[str, str | None] = {"value": None}
    monkeypatch.delenv(FEATURES_ENV_VAR, raising=False)
    monkeypatch.setattr(features_cli, "IS_WINDOWS", True)
    monkeypatch.setattr(features_cli, "read_user_environment_value", lambda: state["value"])
    return state


def test_listing_shows_running_host_value_and_warns_on_difference(
    saved_user_value: dict[str, str | None], monkeypatch: pytest.MonkeyPatch
) -> None:
    saved_user_value["value"] = "runner_pool"
    monkeypatch.setattr(
        features_cli, "find_running_host", lambda: features_cli.RunningHost(42, "")
    )
    result = CliRunner().invoke(features_cli.features_command, [])
    assert "running host" in result.stdout
    runner_pool = next(line for line in result.stdout.splitlines() if "runner_pool" in line)
    assert runner_pool.split()[-1] == "off"  # saved on, but the host does not have it
    assert "pid 42" in result.stderr
    assert "new terminal" in result.stderr


def test_listing_without_host_says_so_and_does_not_claim_an_effect(
    saved_user_value: dict[str, str | None], monkeypatch: pytest.MonkeyPatch
) -> None:
    saved_user_value["value"] = "runner_pool"
    monkeypatch.setattr(features_cli, "find_running_host", lambda: None)
    result = CliRunner().invoke(features_cli.features_command, ["--json"])
    payload = json.loads(result.stdout)
    assert payload["host_running"] is False
    assert payload["warnings"] == []
    assert all(flag["effective_for_runners"] is None for flag in payload["flags"])
    assert "no host running" in CliRunner().invoke(features_cli.features_command, []).stdout


def test_matching_host_value_gives_no_warning(
    saved_user_value: dict[str, str | None], monkeypatch: pytest.MonkeyPatch
) -> None:
    saved_user_value["value"] = "runner_pool"
    monkeypatch.setattr(
        features_cli, "find_running_host", lambda: features_cli.RunningHost(7, "runner_pool")
    )
    result = CliRunner().invoke(features_cli.features_command, [])
    assert result.stderr == ""


def test_host_mismatch_warning_skips_unreadable_environment() -> None:
    assert features_cli.host_mismatch_warning(features_cli.RunningHost(7, None), "a") is None
    assert features_cli.host_mismatch_warning(None, "a") is None
    assert features_cli.host_mismatch_warning(features_cli.RunningHost(7, ""), None) is None


def test_find_running_host_reads_the_live_daemons_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import psutil

    from omnigent import cli
    from omnigent.host import daemon_lifecycle

    dead = SimpleNamespace(pid=1)
    live = SimpleNamespace(pid=2)
    monkeypatch.setattr(cli, "_list_daemon_records", lambda: [dead, live])
    monkeypatch.setattr(daemon_lifecycle, "record_owner_is_live", lambda r: r is live)
    monkeypatch.setattr(
        psutil,
        "Process",
        lambda pid: SimpleNamespace(environ=lambda: {FEATURES_ENV_VAR: "runner_pool", "pid": pid}),
    )
    assert features_cli.find_running_host() == features_cli.RunningHost(2, "runner_pool")


def test_find_running_host_none_when_registry_empty_or_environment_unreadable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import psutil

    from omnigent import cli
    from omnigent.host import daemon_lifecycle

    monkeypatch.setattr(cli, "_list_daemon_records", list)
    assert features_cli.find_running_host() is None

    monkeypatch.setattr(cli, "_list_daemon_records", lambda: [SimpleNamespace(pid=3)])
    monkeypatch.setattr(daemon_lifecycle, "record_owner_is_live", lambda _r: True)

    def denied(_pid: int) -> None:
        raise psutil.AccessDenied(3)

    monkeypatch.setattr(psutil, "Process", denied)
    assert features_cli.find_running_host() == features_cli.RunningHost(3, None)


# ── Host start-up fallback ───────────────────────────────────────


def _saved(monkeypatch: pytest.MonkeyPatch, value: str | None) -> None:
    monkeypatch.setattr(windows_saved_flags, "IS_WINDOWS", True)
    monkeypatch.setattr(features_cli, "read_user_environment_value", lambda: value)


def test_saved_value_used_when_process_has_none(monkeypatch: pytest.MonkeyPatch) -> None:
    _saved(monkeypatch, "runner_pool")
    environ: dict[str, str] = {}
    assert windows_saved_flags.apply_saved_features(environ) == "runner_pool"
    assert environ == {FEATURES_ENV_VAR: "runner_pool"}


@pytest.mark.parametrize("process_value", ["", "-runner_pool", "usage_page"])
def test_process_value_wins_even_when_empty(
    monkeypatch: pytest.MonkeyPatch, process_value: str
) -> None:
    _saved(monkeypatch, "runner_pool")
    environ = {FEATURES_ENV_VAR: process_value}
    assert windows_saved_flags.apply_saved_features(environ) is None
    assert environ == {FEATURES_ENV_VAR: process_value}


def test_nothing_saved_leaves_environment_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    _saved(monkeypatch, None)
    environ: dict[str, str] = {}
    assert windows_saved_flags.apply_saved_features(environ) is None
    assert environ == {}


def test_non_windows_never_reads_the_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(windows_saved_flags, "IS_WINDOWS", False)
    monkeypatch.setattr(
        features_cli,
        "read_user_environment_value",
        lambda: pytest.fail("must not read the Windows environment"),
    )
    environ: dict[str, str] = {}
    assert windows_saved_flags.apply_saved_features(environ) is None
    assert environ == {}


def test_reads_saved_value_through_winreg(monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.cli.test_features_cli import fake_winreg

    monkeypatch.setattr(windows_saved_flags, "IS_WINDOWS", True)
    monkeypatch.setattr(features_cli, "IS_WINDOWS", True)
    monkeypatch.setattr(
        features_cli, "_load_winreg", lambda: fake_winreg({FEATURES_ENV_VAR: "usage_page"})
    )
    environ: dict[str, str] = {}
    assert windows_saved_flags.apply_saved_features(environ) == "usage_page"


def test_host_callback_applies_only_when_starting_a_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    applied: list[bool] = []
    monkeypatch.setattr(windows_saved_flags, "apply_saved_features", lambda: applied.append(True))

    @click.group(invoke_without_command=True)
    def host() -> None:
        pass

    @host.command("status")
    def status() -> None:
        pass

    windows_saved_flags.wrap_host_callback(host)
    runner = CliRunner()
    assert runner.invoke(host, ["status"]).exit_code == 0
    assert applied == []
    assert runner.invoke(host, []).exit_code == 0
    assert applied == [True]
