"""Behaviour of the Windows seams used by the Claude native bridge."""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from types import ModuleType, SimpleNamespace
from typing import Any, NamedTuple

import pytest

from omnigent.harnesses.claude_native import bridge as claude_bridge
from omnigent.harnesses.claude_native import windows_bridge
from omnigent.native import mux as native_mux


def _capture_run(monkeypatch: pytest.MonkeyPatch) -> list[tuple[list[str], dict[str, Any]]]:
    calls: list[tuple[list[str], dict[str, Any]]] = []

    def _fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append((cmd, kwargs))
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(subprocess, "run", _fake_run)
    return calls


@pytest.mark.parametrize(("windows", "program"), [(True, "psmux"), (False, "tmux")])
def test_run_mux_selects_program_and_decodes_lossily(
    monkeypatch: pytest.MonkeyPatch, windows: bool, program: str
) -> None:
    calls = _capture_run(monkeypatch)
    monkeypatch.setattr(native_mux, "psmux_on_path", lambda: None)
    monkeypatch.setattr(claude_bridge, "IS_WINDOWS", windows)

    windows_bridge.run_mux(["tmux", "-S", "sock", "list-panes"], check=False)

    cmd, kwargs = calls[0]
    assert cmd == [program, "-S", "sock", "list-panes"]
    assert kwargs["encoding"] == "utf-8"
    assert kwargs["errors"] == "replace"
    assert kwargs["check"] is False


def test_run_mux_keeps_caller_text_options(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _capture_run(monkeypatch)

    windows_bridge.run_mux(["tmux", "x"], encoding="latin-1", errors="strict")

    assert calls[0][1]["encoding"] == "latin-1"
    assert calls[0][1]["errors"] == "strict"


def test_load_buffer_args_target_only_on_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(claude_bridge, "IS_WINDOWS", True)
    assert windows_bridge.load_buffer_args("b", "/p", "s:0.0") == (
        "load-buffer",
        "-b",
        "b",
        "-t",
        "s:0.0",
        "/p",
    )
    monkeypatch.setattr(claude_bridge, "IS_WINDOWS", False)
    assert windows_bridge.load_buffer_args("b", "/p", "s:0.0") == (
        "load-buffer",
        "-b",
        "b",
        "/p",
    )


@pytest.mark.parametrize(("windows", "expected"), [(True, None), (False, "3")])
def test_dead_pane_exit_status_is_unknown_on_windows(windows: bool, expected: str | None) -> None:
    class State(NamedTuple):
        alive: bool | None
        exited: bool = False
        exit_status: str | None = None

    wrapped = windows_bridge.wrap_claude_pane_state(
        lambda _socket, _target: State(False, exited=True, exit_status="3"),
        SimpleNamespace(IS_WINDOWS=windows),
    )
    assert wrapped("socket", "main") == State(False, exited=True, exit_status=expected)


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        (r"C:\u\.claude\projects\p\s\subagents\a.jsonl", True),
        (r"C:\u\.claude\projects\p\s.jsonl", False),
        ("/home/u/.claude/subagents/a.jsonl", False),
        (None, False),
    ],
)
def test_is_subagent_transcript_path(path: object, expected: bool) -> None:
    assert windows_bridge.is_subagent_transcript_path(path) is expected


def test_bridge_http_server_binds_without_address_reuse_flag() -> None:
    server = windows_bridge.BridgeHTTPServer(("127.0.0.1", 0), lambda *a, **k: None)
    try:
        assert server.allow_reuse_address is False
        assert server.server_address[1] > 0
    finally:
        server.server_close()


def _short_name(path: str) -> str:
    import ctypes

    buffer = ctypes.create_unicode_buffer(32768)
    vars(ctypes)["WinDLL"]("kernel32").GetShortPathNameW(path, buffer, len(buffer))
    return buffer.value


@pytest.mark.windows_only
def test_bridge_dir_in_short_form_is_under_its_long_form_root(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A hook process can see the temp dir as C:\Users\USERNA~1\... while the root is long.
    import omnigent.cli  # noqa: F401  (installs the fork patches)
    from omnigent.harnesses.claude_native import bridge

    root = tmp_path / "temp dir with a long name" / "claude-native"
    root.mkdir(parents=True)
    short_root = _short_name(str(root))
    if "~" not in short_root:
        pytest.skip("8.3 short names are disabled on this volume")
    monkeypatch.setattr(bridge, "_BRIDGE_ROOT", root)
    monkeypatch.setattr(bridge, "_TRUSTED_PARENT", root.parent)

    target = bridge._absolute_syntactic_path(bridge.Path(short_root) / "session")

    assert bridge._trusted_parent_for_bridge_dir(target) == root.parent


@pytest.mark.parametrize(("windows", "program"), [(True, "psmux"), (False, "tmux")])
@pytest.mark.parametrize(
    "drive",
    [
        lambda bridge: bridge._run_tmux("sock", "send-keys", "-t", "main", "Enter"),
        lambda bridge: bridge._capture_pane("sock", "main"),
        lambda bridge: bridge._claude_pane_state("sock", "main"),
        lambda bridge: bridge._usable_composer_height("sock", "main").__enter__(),
    ],
    ids=["send", "capture", "pane-state", "composer-height"],
)
def test_bridge_spawns_the_host_multiplexer(
    monkeypatch: pytest.MonkeyPatch,
    drive: Callable[[ModuleType], object],
    windows: bool,
    program: str,
) -> None:
    import omnigent.cli  # noqa: F401  (installs the fork patches)
    from omnigent.harnesses.claude_native import bridge

    calls = _capture_run(monkeypatch)
    monkeypatch.setattr(native_mux, "psmux_on_path", lambda: None)
    monkeypatch.setattr(bridge, "IS_WINDOWS", windows)

    drive(bridge)

    assert [cmd[:3] for cmd, _ in calls] == [[program, "-S", "sock"]]
