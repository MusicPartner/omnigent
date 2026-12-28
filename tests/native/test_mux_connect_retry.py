"""A psmux command that found no local port is tried again; panes are not polled too often."""

from __future__ import annotations

import asyncio
import subprocess
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from omnigent.harnesses.claude_native import windows_bridge
from omnigent.native import mux, windows_mux_shim
from omnigent.terminals import psmux

_IN_USE = "psmux: Only one usage of each socket address is normally permitted. (os error 10048)"
_NONE_LEFT = "psmux: The system lacked sufficient buffer space. (os error 10055)"
_TIMED_OUT = "psmux: no response from server (timed out)"
# What a person types may hold the very text that psmux reports.
_KEYS = ("send-keys", "-t", "main", "-l", "--", "it says (os error 10048)")
_TRIES = len(mux.MUX_CONNECT_WAITS_S) + 1


@pytest.fixture(autouse=True)
def _no_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mux, "psmux_on_path", lambda: None)
    monkeypatch.setattr(psmux, "psmux_executable", lambda: "psmux")
    monkeypatch.setattr(mux, "MUX_CONNECT_WAITS_S", (0,) * (_TRIES - 1))
    monkeypatch.setattr(psmux, "MUX_CONNECT_WAITS_S", (0,) * (_TRIES - 1))


def _instance(tmp_path: Path) -> psmux.PsmuxTerminalInstance:
    return psmux.PsmuxTerminalInstance(
        name="t",
        session_key="s",
        socket_path=tmp_path / "sock",
        private_dir=tmp_path,
        command="cmd.exe",
    )


def _psmux_that_reports(monkeypatch: pytest.MonkeyPatch, errors: list[str]) -> list[list[str]]:
    """Replace every process start: each start takes the next error, ``""`` for success."""
    started: list[list[str]] = []

    def next_error(argv: list[str]) -> str:
        started.append(argv)
        return errors[len(started) - 1]

    def run(argv: list[str], *, check: bool = False, **options: Any) -> Any:
        error = next_error(argv)
        code = 1 if error else 0
        as_text = options.get("text") or options.get("encoding")
        stderr = error if as_text else error.encode()
        if check and code:
            raise subprocess.CalledProcessError(code, argv, "", stderr)
        return subprocess.CompletedProcess(argv, code, "" if as_text else b"", stderr)

    async def create(*argv: str, **_options: Any) -> Any:
        error = next_error(list(argv))

        async def communicate() -> tuple[bytes, bytes]:
            return b"", error.encode()

        return SimpleNamespace(returncode=1 if error else 0, communicate=communicate)

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", create)
    return started


def _claude(_folder: Path) -> None:
    command = ["tmux", "-S", "sock", *_KEYS]
    windows_bridge.run_mux(command, capture_output=True, text=True).check_returncode()


def _copilot_and_codex(_folder: Path) -> None:
    library = windows_mux_shim.proxy_subprocess(subprocess, lambda: True)
    library.run(["tmux", *_KEYS], capture_output=True, check=True)


def _terminal(folder: Path) -> None:
    asyncio.run(_instance(folder)._tmux(*_KEYS))


def _terminal_output(folder: Path) -> None:
    asyncio.run(_instance(folder)._tmux_output("list-panes"))


@pytest.mark.parametrize("command", [_claude, _copilot_and_codex, _terminal, _terminal_output])
@pytest.mark.parametrize(
    ("errors", "succeeds"),
    [
        pytest.param([""], True, id="at-once"),
        pytest.param([_IN_USE, _NONE_LEFT, ""], True, id="third-try"),
        pytest.param([_IN_USE] * _TRIES, False, id="never"),
        # The server may have read these keys: a second try could type them twice.
        pytest.param([_TIMED_OUT], False, id="other-failure"),
        pytest.param([_IN_USE, _TIMED_OUT], False, id="other-failure-later"),
    ],
)
def test_only_a_command_that_found_no_port_is_tried_again(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    command: Callable[[Path], None],
    errors: list[str],
    succeeds: bool,
) -> None:
    started = _psmux_that_reports(monkeypatch, errors)

    if succeeds:
        command(tmp_path)
    else:
        with pytest.raises((RuntimeError, subprocess.CalledProcessError)):
            command(tmp_path)

    assert len(started) == len(errors)
    assert all(argv == started[0] for argv in started)


@pytest.mark.parametrize(
    ("woken", "grace", "changing", "previous", "expected"),
    [
        pytest.param(False, False, True, 0.2, 0.5, id="working"),
        pytest.param(True, False, True, 0.5, 0.2, id="a-person-typed"),
        pytest.param(False, True, False, 0.2, 0.2, id="message-just-sent"),
        pytest.param(False, False, False, 0.5, 1.0, id="quiet"),
    ],
)
def test_a_working_pane_is_looked_at_twice_a_second(
    tmp_path: Path, woken: bool, grace: bool, changing: bool, previous: float, expected: float
) -> None:
    detector: Any = SimpleNamespace(changed_this_tick=changing, quiescent_for=lambda _s: True)

    interval = _instance(tmp_path)._next_watch_interval(
        previous,
        0.2,
        detector=detector,
        woken=woken,
        backoff_enabled=True,
        backoff_allowed=None,
        hold_base_until=10.0 if grace else 0.0,
        now=5.0,
    )

    assert interval == expected
