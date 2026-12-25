"""Stop, mid-turn messages and readiness of the native Copilot terminal on every platform."""

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from omnigent.harnesses.copilot_native import bridge

_IDLE = "❯ \n Interactive · Manual Approval · / commands · ? help · tab next tab"
_BUSY = " ● Working · 111 B          ctrl+c interrupt\n❯ \n Interactive · Manual Approval"
_DRAFT = "❯ half a sentence\n Interactive · Manual Approval · @ files/sessions · # issues"
_EXIT_ARMED = "❯ \n ctrl+c again to exit"


class _Cli:
    """A CLI that stops its turn on the first Ctrl+C and quits on a second one when idle."""

    def __init__(
        self, pane: str = _BUSY, *, frames_to_stop: int = 1, frozen: bool = False
    ) -> None:
        self.pane = pane
        self.frames_to_stop = frames_to_stop
        self.frozen = frozen
        self.keys: list[str] = []
        self._frame = 0

    def capture(self, _socket: str, _target: str) -> str:
        if self.pane == _BUSY and not self.frozen:
            self._frame += 1
            if self.keys:
                self.frames_to_stop -= 1
                if self.frames_to_stop <= 0:
                    self.pane = _IDLE
                    return self.pane
            return f"{self.pane}\n{'.' * (self._frame % 4)}"
        return self.pane

    def run_tmux(self, _socket: str, *args: str) -> None:
        self.keys.append(args[-1])
        if self.pane != _BUSY:
            self.pane = _EXIT_ARMED


@pytest.fixture
def bridge_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(bridge, "_BRIDGE_ROOT", tmp_path / "root")
    monkeypatch.setattr(bridge, "_POLL_INTERVAL_S", 0.001)
    folder = tmp_path / "root" / "session"
    bridge.prepare_bridge_files(folder)
    bridge.write_tmux_target(folder, socket_path=Path("sock"), tmux_target="cop:0.0")
    return folder


def _connect(monkeypatch: pytest.MonkeyPatch, cli: _Cli) -> _Cli:
    monkeypatch.setattr(bridge, "_capture_pane", cli.capture)
    monkeypatch.setattr(bridge, "_run_tmux", cli.run_tmux)
    monkeypatch.setattr(bridge, "_session_alive", lambda _socket, _target: True)
    return cli


@pytest.mark.parametrize(
    ("pane", "sent"),
    [
        (_BUSY, ["C-c"]),
        (_IDLE, []),
        (_DRAFT, []),
        (_EXIT_ARMED, []),
        (f"the footer says ctrl+c interrupt\n{_IDLE}", []),
        (f"the docs mention / commands\n\n\n{_BUSY}", ["C-c"]),
    ],
    ids=["busy", "idle", "draft", "exit-armed", "quoted-hint", "quoted-footer"],
)
def test_stop_sends_ctrl_c_only_while_a_turn_is_open(
    bridge_dir: Path, monkeypatch: pytest.MonkeyPatch, pane: str, sent: list[str]
) -> None:
    keys: list[str] = []
    monkeypatch.setattr(bridge, "_capture_pane", lambda _s, _t: _IDLE if keys else pane)
    monkeypatch.setattr(bridge, "_run_tmux", lambda _s, *args: keys.append(args[-1]))
    bridge.inject_interrupt(bridge_dir, timeout_s=0.5)
    assert keys == sent


def test_repeated_and_simultaneous_stops_send_one_ctrl_c(
    bridge_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cli = _connect(monkeypatch, _Cli(frames_to_stop=5))
    clicks = [
        threading.Thread(target=bridge.inject_interrupt, args=(bridge_dir,)) for _ in range(5)
    ]
    for click in clicks:
        click.start()
    for click in clicks:
        click.join()
    bridge.inject_interrupt(bridge_dir)
    assert cli.keys == ["C-c"]

    # The next turn can be stopped again.
    cli.pane, cli.frames_to_stop = _BUSY, 2
    bridge.inject_interrupt(bridge_dir)
    assert cli.keys == ["C-c", "C-c"]


def test_stops_do_not_pile_up_in_a_cli_that_reads_no_keys(
    bridge_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnigent._fork import copilot_native_pane

    monkeypatch.setattr(copilot_native_pane, "_STOP_CONFIRM_S", 0.01)
    cli = _connect(monkeypatch, _Cli(frozen=True))
    for _ in range(3):
        bridge.inject_interrupt(bridge_dir)
    assert cli.keys == ["C-c"]


def test_stop_reports_a_terminal_it_cannot_read(
    bridge_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cli = _connect(monkeypatch, _Cli(""))
    with pytest.raises(RuntimeError, match="nothing was stopped"):
        bridge.inject_interrupt(bridge_dir)
    assert cli.keys == []


def test_kill_session_ends_the_terminal(bridge_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[tuple[str, ...]] = []
    monkeypatch.setattr(bridge, "_run_tmux", lambda _s, *args: sent.append(args))
    bridge.kill_session(bridge_dir, timeout_s=0.5)
    assert sent == [("kill-session", "-t", "cop:0.0")]


def test_a_message_waits_for_a_still_pane_only_while_no_turn_is_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    starting = iter(f"loading {step}" for step in range(4))
    captures: list[str] = []

    def capture(_socket: str, _target: str) -> str:
        captures.append(next(starting, _IDLE))
        return captures[-1]

    monkeypatch.setattr(bridge, "_POLL_INTERVAL_S", 0.001)
    monkeypatch.setattr(bridge, "_capture_pane", capture)
    bridge._settle_pane("sock", "cop:0.0", timeout_s=5)
    assert captures[-1 - bridge._SETTLE_STABLE_POLLS :] == [_IDLE] * 4

    cli = _connect(monkeypatch, _Cli())
    started = time.monotonic()
    bridge._settle_pane("sock", "cop:0.0", timeout_s=30)
    assert time.monotonic() - started < 1
    assert cli.pane == _BUSY


def test_a_turn_that_opens_during_the_wait_ends_it(monkeypatch: pytest.MonkeyPatch) -> None:
    from omnigent._fork import copilot_native_pane

    monkeypatch.setattr(copilot_native_pane, "_SETTLE_SLICE_S", 0.05)
    monkeypatch.setattr(bridge, "_POLL_INTERVAL_S", 0.001)
    frames = iter(f"sending {step}" for step in range(3))
    cli = _Cli()
    monkeypatch.setattr(
        bridge, "_capture_pane", lambda s, t: next(frames, "") or cli.capture(s, t)
    )
    started = time.monotonic()
    bridge._settle_pane("sock", "cop:0.0", timeout_s=30)
    assert time.monotonic() - started < 5


@pytest.mark.parametrize(("lines", "needle"), [(10, "line 10"), (11, "")])
def test_only_text_the_composer_shows_is_waited_for(lines: int, needle: str) -> None:
    content = "\n".join(f"line {number}" for number in range(1, lines + 1))
    assert bridge._submit_needle(content) == needle


@pytest.mark.parametrize(
    ("pane", "ready"), [(_IDLE, True), (_BUSY, True), (_DRAFT, True), ("Loading", False)]
)
def test_a_draft_or_an_open_turn_counts_as_started(
    bridge_dir: Path, monkeypatch: pytest.MonkeyPatch, pane: str, ready: bool
) -> None:
    _connect(monkeypatch, _Cli(pane))
    assert bridge.wait_for_ready(bridge_dir, timeout_s=0.05) is ready
