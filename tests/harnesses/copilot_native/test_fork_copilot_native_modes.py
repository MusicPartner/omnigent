"""The modes of native Copilot: its first input, what its screen confirms, what its review leaves.

The screens and records are those of Copilot CLI 1.0.129.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from omnigent._fork import copilot_native_modes as native_modes
from omnigent._fork import copilot_native_review as review
from omnigent._fork.copilot_modes import EXECUTION, EXECUTION_MODES, LABEL, MODE, PERMISSION_MODES
from omnigent._fork.copilot_native_modes import Modes
from omnigent.errors import OmnigentError
from omnigent.harnesses.copilot_native import bridge
from omnigent.inner.datamodel import TerminalEnvSpec
from tests._helpers.polling import poll_until

_PICKER = """╭──────────────────────────────────────────╮
│ Enable autopilot mode                    │
│ ❯ 1. Enable all permissions (recommended)│
│   2. Use Assisted Permissions for this session │
│   3. Use Manual Approval for this session │
╰──────────────────────────────────────────╯"""


@pytest.mark.parametrize(
    ("labels", "expected"),
    [
        ({LABEL: "copilot-native", MODE: "assisted"}, Modes("assisted")),
        ({LABEL: "copilot-native", MODE: "manual", EXECUTION: "plan"}, Modes("manual", "plan")),
        ({LABEL: "copilot-native", MODE: "yolo"}, None),
        # The choice was made for Copilot without a terminal.
        ({LABEL: "copilot", MODE: "allow-all"}, None),
        ({MODE: "allow-all"}, None),
        ({}, None),
    ],
)
def test_only_the_servers_enrolment_gives_a_mode(
    labels: dict[str, str], expected: Modes | None
) -> None:
    assert native_modes.chosen_modes(labels) == expected


@pytest.mark.parametrize("permission", PERMISSION_MODES)
@pytest.mark.parametrize("execution", EXECUTION_MODES)
def test_the_mode_is_the_first_input_of_every_start(permission: str, execution: str) -> None:
    spec = TerminalEnvSpec(command="copilot", args=["--resume", "s1"])
    started = native_modes.with_modes(spec, Modes(permission, execution), "1.0.129-0")
    start = "plan" if execution == "plan" else "interactive"
    assert started.args == ["--resume", "s1", "--mode", start, "-i", f"/permissions {permission}"]


def test_a_copilot_that_does_not_know_the_modes_is_refused_except_for_manual_review() -> None:
    spec = TerminalEnvSpec(command="copilot", args=[])
    assert native_modes.with_modes(spec, Modes(), "1.0.128") is spec
    for modes in (Modes("assisted"), Modes("allow-all"), Modes("manual", "plan")):
        with pytest.raises(OmnigentError, match=r"1\.0\.128 does not know .* 1\.0\.129 or newer"):
            native_modes.with_modes(spec, modes, "1.0.128")


@pytest.mark.parametrize(
    "argument",
    ["--allow-all", "--allow-tool=shell", "--yolo", "-i", "-iGo", "--interactive=Go", "-p"],
)
def test_an_argument_that_gets_around_the_mode_is_refused(argument: str) -> None:
    spec = TerminalEnvSpec(command="copilot", args=[argument])
    with pytest.raises(OmnigentError, match="cannot be combined with the permission mode"):
        native_modes.with_modes(spec, Modes(), "1.0.129")


class _Screen:
    """Copilot's pane: each key press may bring the next screen."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, first: str) -> None:
        self.text = first
        self.keys: list[tuple[str, ...]] = []
        self.react: Callable[[tuple[str, ...]], str | None] = lambda _keys: None
        monkeypatch.setattr(bridge, "_session_alive", lambda *_target: True)
        monkeypatch.setattr(bridge, "_capture_pane", lambda *_target: self.text)
        monkeypatch.setattr(bridge, "_run_tmux", self._run)
        monkeypatch.setattr(native_modes, "_POLL_S", 0.01)

    def _run(self, _socket: str, *args: str) -> None:
        keys = args[args.index("-t") + 2 :]
        self.keys.append(keys)
        self.text = self.react(keys) or self.text


def _screen(policy: str, mode: str, typed: str = "") -> str:
    # The answer wraps beside the border of the sidebar.
    return (
        f" ● Permission policy: {policy} for this  ┃\n   session                    ┃\n"
        f"   Execution mode: {mode}\n\n"
        f"╻{'▄' * 40}\n┃ {typed}\n╹{'▀' * 40}\n · / commands   gpt-4.1\n"
    )


@pytest.mark.parametrize(
    ("modes", "policy", "execution"),
    [
        (Modes(), "Manual Approval", "interactive"),
        (Modes("assisted", "plan"), "Assisted Permissions", "plan"),
        (Modes("allow-all", "autopilot"), "Allow All", "autopilot"),
    ],
)
def test_copilots_own_answer_confirms_the_modes(
    monkeypatch: pytest.MonkeyPatch, modes: Modes, policy: str, execution: str
) -> None:
    screen = _Screen(monkeypatch, _screen(policy, execution))
    native_modes.confirm_modes("socket", "main", modes)
    assert screen.keys == []


def test_autopilot_keeps_the_chosen_permissions(monkeypatch: pytest.MonkeyPatch) -> None:
    """Copilot's own question offers all permissions first."""
    screen = _Screen(monkeypatch, _screen("Manual Approval", "interactive"))
    steps = {
        ("-l", "/autopilot on"): _screen("Manual Approval", "interactive", "/autopilot on"),
        ("Enter",): _screen("Manual Approval", "interactive").split("╻")[0] + _PICKER,
        ("3",): _screen("Manual Approval", "autopilot"),
    }
    screen.react = steps.get
    native_modes.confirm_modes("socket", "main", Modes("manual", "autopilot"))
    assert screen.keys == list(steps)


@pytest.mark.parametrize(
    "shown",
    [
        _screen("Allow All", "interactive"),
        _screen("Assisted Permissions", "plan"),
        "Unknown command: /permissions",
    ],
    ids=["looser", "other-execution", "unknown-command"],
)
def test_a_mode_copilot_does_not_confirm_is_refused(
    monkeypatch: pytest.MonkeyPatch, shown: str
) -> None:
    monkeypatch.setattr(native_modes, "_CONFIRM_S", 0.1)
    _Screen(monkeypatch, shown)
    with pytest.raises(OmnigentError, match="did not confirm the permission mode assisted"):
        native_modes.confirm_modes("socket", "main", Modes("assisted"))


def test_the_last_recorded_mode_counts_and_text_that_looks_like_one_does_not(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(native_modes, "_RECORD_S", 0.0)
    log = tmp_path / "events.jsonl"
    assert native_modes.recorded_modes(log) == Modes()
    changed, forged = (
        {"type": kind, "data": {"allowAllPermissionMode": mode}}
        for kind, mode in (("session.permissions_changed", "auto"), ("tool.result", "on"))
    )
    forged["data"]["content"] = "session.permissions_changed"
    older = {"type": "session.permissions_changed", "data": {"allowAllPermissionMode": "on"}}
    lines = [json.dumps(record) + "\n" for record in (older, changed, forged)]
    # The last record is still being written.
    log.write_text("".join(lines) + json.dumps(older), encoding="utf-8")
    assert native_modes.recorded_modes(log) == Modes("assisted")


# What Copilot's review leaves open


class _Leftover:
    """One question on Copilot's screen, and the web that answers it."""

    def __init__(self, folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.log = folder / "events.jsonl"
        self.log.write_text("", encoding="utf-8")
        self.answer: tuple[bool, str | None] = (True, None)
        self.on_screen = "Set-Content -Path a.txt"
        self.asked: list[dict[str, Any]] = []
        self.keys: list[str] = []
        self.interrupt = Mock(side_effect=lambda _dir: self._complete())
        self.tell = Mock()
        self.relay = SimpleNamespace(_bridge_dir=folder, _closed=threading.Event())
        self.questions = review.LeftoverQuestions(self.relay, self._ask, self.tell)  # type: ignore[arg-type]
        monkeypatch.setattr(bridge, "capture_copilot_pane", lambda _dir: self._pane())
        monkeypatch.setattr(bridge, "send_copilot_pane_keys", self._press)
        monkeypatch.setattr(bridge, "inject_interrupt", self.interrupt)
        monkeypatch.setattr(review, "_POLL_S", 0.01)
        monkeypatch.setattr(review, "_KEY_S", 0.1)
        monkeypatch.setattr(review, "_REVIEW_S", 0.3)

    def _pane(self) -> str:
        # The box breaks a long command anywhere.
        shown = f"│ {self.on_screen[:9]} │\n│ {self.on_screen[9:]} │"
        rows = ("❯ 1. Yes      ", "  2. Yes, and do not ask again ", "  3. No, and tell ")
        return "\n".join([shown, *(f"│ {row}│" for row in rows)])

    def _ask(self, request: dict[str, Any], _gone: Callable[[], bool]) -> tuple[bool, str | None]:
        self.asked.append(request)
        return self.answer

    def _press(self, _dir: Path, *keys: str) -> None:
        self.keys.extend(keys)
        self._complete()

    def _record(self, kind: str, **data: object) -> None:
        with self.log.open("a", encoding="utf-8") as log:
            log.write(json.dumps({"type": kind, "data": {"requestId": "r1", **data}}) + "\n")

    def _complete(self) -> None:
        self._record("permission.completed")

    def run(self) -> None:
        """Let Copilot ask, and wait until the watcher is done."""
        self.questions.expect(self.log)
        request = {
            "kind": "shell",
            "shellType": "powershell",
            "fullCommandText": "Set-Content -Path a.txt",
        }
        self._record("permission.requested", permissionRequest=request)
        poll_until(lambda: not self.questions._running, timeout_s=20, interval_s=0.01)


@pytest.fixture
def leftover(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Leftover:
    return _Leftover(tmp_path, monkeypatch)


@pytest.mark.parametrize(("approved", "key"), [(True, "1"), (False, "3")])
def test_a_card_answers_what_copilots_review_left_open(
    leftover: _Leftover, approved: bool, key: str
) -> None:
    leftover.answer = (approved, None)
    leftover.run()
    command = {"command": "Set-Content -Path a.txt"}
    assert leftover.asked == [{"toolName": "powershell", "toolInput": command}]
    # Never "do not ask again".
    assert leftover.keys == [key]
    assert not leftover.interrupt.called and not leftover.tell.called


def test_a_question_nobody_answers_ends_with_a_notice(leftover: _Leftover) -> None:
    leftover.answer = (False, "Nobody answered the approval request.")
    leftover.run()
    assert leftover.keys == ["3"]
    (message,) = leftover.tell.call_args.args
    assert "Set-Content -Path a.txt" in message and "Nobody answered" in message


def test_an_approval_never_goes_to_another_question(leftover: _Leftover) -> None:
    leftover.on_screen = "Remove-Item -Recurse other"
    leftover.run()
    assert leftover.keys == []
    # Nothing ran: the turn is stopped, and the chat says why.
    assert leftover.interrupt.called
    assert "could not be passed on" in leftover.tell.call_args.args[0]


def test_an_accepted_plan_goes_on_without_autopilot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pane = """│ ❯ 1. Accept plan and build on autopilot + allow all │
│   2. Accept plan and continue in Interactive │
│   3. Exit plan mode │"""
    keys: list[str] = []
    monkeypatch.setattr(bridge, "capture_copilot_pane", lambda _dir: pane)
    monkeypatch.setattr(
        bridge, "send_copilot_pane_keys", lambda _dir, *pressed: keys.extend(pressed)
    )
    review.accept_plan(tmp_path)
    poll_until(lambda: bool(keys), timeout_s=20, interval_s=0.01)
    assert keys == ["2"]
