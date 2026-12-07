"""Terminal control commands must select the native host's multiplexer."""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import click
import pytest

from omnigent.harnesses.claude_native import bridge, main, windows_launch
from omnigent.native import mux as native_mux
from omnigent.native import native_cost_popup
from omnigent.native.mux import (
    terminal_mux_command,
    terminal_mux_exit_status,
    terminal_mux_load_buffer_args,
    terminal_mux_program,
)
from omnigent.terminals import ws_common

_REAL_PSMUX_ON_PATH = native_mux.psmux_on_path


@pytest.fixture(autouse=True)
def _psmux_not_on_path(monkeypatch: pytest.MonkeyPatch) -> None:
    """Wiring tests compare argv with the bare name; the PATH tests restore the resolver."""
    monkeypatch.setattr(native_mux, "psmux_on_path", lambda: None)


@pytest.mark.parametrize("windows,binary", [(False, "tmux"), (True, "psmux")])
def test_mux_program_and_command_prefix_select_host_binary(
    windows: bool, binary: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert terminal_mux_program(windows=windows) == binary
    assert terminal_mux_command("private socket", windows=windows) == [
        binary,
        "-S",
        "private socket",
    ]


@pytest.mark.parametrize("windows", [False, True], ids=["tmux", "psmux"])
def test_buffer_load_arguments_preserve_literal_paths_and_session_target(windows: bool) -> None:
    paste_path = 'D:\\work space\\東京\\paste "literal".bin'
    target = "resumed session:0.1"
    expected_target = ("-t", target) if windows else ()
    actual = terminal_mux_load_buffer_args("private buffer", paste_path, target, windows=windows)
    assert actual == (
        "load-buffer",
        "-b",
        "private buffer",
        *expected_target,
        paste_path,
    )


@pytest.mark.parametrize("windows,binary", [(True, "psmux"), (False, "tmux")])
def test_claude_bridge_routes_control_capture_and_liveness(
    monkeypatch: pytest.MonkeyPatch, windows: bool, binary: str
) -> None:
    run = Mock(
        side_effect=[
            subprocess.CompletedProcess([], 0, "", ""),
            subprocess.CompletedProcess([], 0, "ready", ""),
            subprocess.CompletedProcess([], 0, "0", ""),
        ]
    )
    monkeypatch.setattr(bridge, "IS_WINDOWS", windows)
    # The bridge imports subprocess inside each helper, as upstream does.
    monkeypatch.setattr(subprocess, "run", run)
    bridge._run_tmux("private socket", "send-keys", "-t", "main", "Enter")
    assert bridge._capture_pane("private socket", "main") == "ready"
    assert bridge._claude_pane_state("private socket", "main").alive is True
    assert [call.args[0][:3] for call in run.call_args_list] == [
        [binary, "-S", "private socket"]
    ] * 3


@pytest.mark.parametrize("windows,binary", [(True, "psmux"), (False, "tmux")])
async def test_websocket_liveness_selects_host_mux(
    monkeypatch: pytest.MonkeyPatch, windows: bool, binary: str
) -> None:
    process = SimpleNamespace(returncode=0, communicate=AsyncMock(return_value=(b"0", b"")))
    spawn = AsyncMock(return_value=process)
    monkeypatch.setattr(ws_common, "IS_WINDOWS", windows)
    monkeypatch.setattr(native_mux, "_HOST_MUX_IS_WINDOWS", windows)
    # ws_common spawns through a proxy that forwards to the real ``asyncio``.
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    assert await ws_common._tmux_session_alive("private socket", "main") is True
    assert await ws_common._check_pane_dead_definitive("private socket", "main") is False
    assert [call.args[:3] for call in spawn.call_args_list] == [
        (binary, "-S", "private socket")
    ] * 2


@pytest.mark.parametrize("windows,binary", [(True, "psmux"), (False, "tmux")])
def test_popup_queries_and_launches_use_host_mux(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, windows: bool, binary: str
) -> None:
    run = Mock(
        side_effect=[
            subprocess.CompletedProcess([], 0, "client", ""),
            subprocess.CompletedProcess([], 0, "123", ""),
            subprocess.CompletedProcess([], 0, "0 124", ""),
        ]
    )
    popen = Mock()
    monkeypatch.setattr(native_cost_popup, "IS_WINDOWS", windows)
    # The popup helpers import subprocess locally, so patch the real functions.
    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(subprocess, "Popen", popen)
    assert native_cost_popup._list_tmux_clients("sock", "main") == ["client"]
    assert native_cost_popup._tmux_window_activity_at("sock", "main") == 123
    assert native_cost_popup._tmux_last_client_input_at("sock", "main") == 124
    assert all(call.args[0][:3] == [binary, "-S", "sock"] for call in run.call_args_list)
    monkeypatch.setattr(native_cost_popup, "_list_tmux_clients", lambda *args: ["client"])
    native_cost_popup.launch_cost_popup(
        "sock",
        "main",
        tmp_path / "config.json",
        session_id="session",
        elicitation_id="approval",
        message="budget",
    )
    native_cost_popup.launch_blocked_notice("sock", "main", message="budget")
    assert all(
        call.args[0][:4] == [binary, "-S", "sock", "display-popup"]
        for call in popen.call_args_list
    )
    assert popen.call_count == 2


def _patch_which(monkeypatch: pytest.MonkeyPatch, which: object) -> None:
    # main's proxy and the Windows launch leaf both resolve executables through ``shutil``.
    monkeypatch.setattr(shutil, "which", which)


@pytest.mark.parametrize("windows,binary", [(True, "psmux"), (False, "tmux")])
def test_claude_preflight_requires_the_selected_mux(
    monkeypatch: pytest.MonkeyPatch, windows: bool, binary: str
) -> None:
    monkeypatch.setattr(windows_launch, "IS_WINDOWS", windows)
    _patch_which(monkeypatch, lambda name: name if name in {"claude", binary} else None)
    monkeypatch.setattr(windows_launch, "psmux_on_path", lambda: "psmux")
    main._preflight_local_tools("claude")
    _patch_which(monkeypatch, lambda name: "claude" if name == "claude" else None)
    monkeypatch.setattr(windows_launch, "psmux_on_path", lambda: None)
    with pytest.raises(click.ClickException, match=f"{binary} was not found"):
        main._preflight_local_tools("claude")


@pytest.mark.parametrize("windows,binary", [(True, "psmux"), (False, "tmux")])
def test_claude_direct_attach_selects_available_host_mux(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, windows: bool, binary: str
) -> None:
    socket = tmp_path / "sock"
    socket.touch()
    prepared = main.PreparedClaudeTerminal(
        session_id="s",
        terminal_id="t",
        bridge_dir=tmp_path,
        reattached=False,
        tmux_socket=socket,
        tmux_target="main",
    )
    monkeypatch.setattr(windows_launch, "IS_WINDOWS", windows)
    _patch_which(monkeypatch, lambda name: name if name == binary else None)
    assert main._can_attach_direct_tmux(prepared) is True
    _patch_which(monkeypatch, lambda name: None)
    assert main._can_attach_direct_tmux(prepared) is False
    assert terminal_mux_command(str(socket), windows=windows) == [binary, "-S", str(socket)]


@pytest.mark.parametrize("windows", [True, False])
@pytest.mark.parametrize("status", [None, "0", "37"])
def test_exit_status_is_unknown_when_the_mux_uses_placeholders(
    windows: bool, status: str | None
) -> None:
    assert terminal_mux_exit_status(status, windows=windows) == (None if windows else status)


@pytest.mark.parametrize("windows", [True, False])
def test_claude_dead_pane_status_requires_mux_support(
    monkeypatch: pytest.MonkeyPatch, windows: bool
) -> None:
    monkeypatch.setattr(bridge, "IS_WINDOWS", windows)
    monkeypatch.setattr(
        subprocess, "run", Mock(return_value=subprocess.CompletedProcess([], 0, "1 0", ""))
    )
    state = bridge._claude_pane_state("sock", "main")
    assert state.alive is False
    assert state.exited is True
    assert state.exit_status == (None if windows else "0")


def test_windows_mux_program_is_the_absolute_psmux_from_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(native_mux, "psmux_on_path", _REAL_PSMUX_ON_PATH)
    installed = tmp_path / "bin"
    installed.mkdir()
    executable = installed / ("psmux.exe" if os.name == "nt" else "psmux")
    executable.write_bytes(b"")
    planted = tmp_path / "workspace"
    planted.mkdir()
    (planted / executable.name).write_bytes(b"")
    monkeypatch.chdir(planted)
    monkeypatch.setenv("PATH", os.pathsep.join([".", "workspace", str(installed)]))
    native_mux._psmux_on_path_cached.cache_clear()
    try:
        found = terminal_mux_program(windows=True)
        assert os.path.normcase(found) == os.path.normcase(str(executable))
    finally:
        native_mux._psmux_on_path_cached.cache_clear()


def test_relative_path_entries_never_resolve_psmux(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(native_mux, "psmux_on_path", _REAL_PSMUX_ON_PATH)
    (tmp_path / ("psmux.exe" if os.name == "nt" else "psmux")).write_bytes(b"")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", ".")
    native_mux._psmux_on_path_cached.cache_clear()
    try:
        assert native_mux.psmux_on_path() is None
        assert terminal_mux_program(windows=True) == "psmux"
    finally:
        native_mux._psmux_on_path_cached.cache_clear()
