"""Pass-through and Windows behaviour of the host/CLI registry wrappers."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import Mock

import click
import pytest

from omnigent import _platform, cli_common
from omnigent.host import local_server
from omnigent.native import native_cost_popup, windows_cost_popup


def test_wrappers_keep_the_upstream_original() -> None:
    for owner, name in (
        (cli_common, "reject_native_on_windows"),
        (local_server, "_terminate_pid"),
        (local_server, "stop_local_omnigent_server"),
        (native_cost_popup, "launch_cost_popup"),
        (native_cost_popup, "launch_blocked_notice"),
    ):
        assert hasattr(getattr(owner, name), "__fork_original__"), name


def test_native_gate_is_a_noop_off_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli_common, "IS_WINDOWS", False)
    cli_common.reject_native_on_windows("claude")


def test_native_gate_keeps_upstream_rejection_without_psmux(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cli_common, "IS_WINDOWS", True)
    monkeypatch.setattr("omnigent.terminals.psmux.native_terminal_supported", lambda: False)
    with pytest.raises(click.ClickException, match="not supported on Windows"):
        cli_common.reject_native_on_windows("claude")


def test_terminate_pid_signals_off_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_platform, "IS_WINDOWS", False)
    monkeypatch.setattr(local_server, "_pid_alive", lambda _pid: False)
    kill = Mock()
    monkeypatch.setattr(local_server.os, "kill", kill)
    local_server._terminate_pid(4242)
    kill.assert_not_called()


def test_popup_shlex_serializes_through_the_popup_hook(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(windows_cost_popup, "build_popup_command", "|".join)
    assert native_cost_popup.shlex.join(["a", "b"]) == "a|b"
    assert native_cost_popup.shlex.quote("x y") == "'x y'"


def test_launchers_skip_windows_popup_without_pwsh(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr("omnigent._platform.IS_WINDOWS", True)
    monkeypatch.setattr(windows_cost_popup.shutil, "which", lambda _name: None)
    listed = Mock()
    monkeypatch.setattr(native_cost_popup, "_list_tmux_clients", listed)
    native_cost_popup.launch_blocked_notice("socket", "pane", message="denied")
    listed.assert_not_called()
