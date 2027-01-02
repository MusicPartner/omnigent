"""Stop, message delivery and readiness of the native Copilot terminal on every platform.

The screens are those of Copilot CLI 1.0.129, with shorter lines.
"""

from __future__ import annotations

import json
import subprocess
import textwrap
import threading
import time
from collections.abc import Callable
from pathlib import Path

import pytest

from omnigent._fork import copilot_native_pane, copilot_native_turns
from omnigent._fork.copilot_native_open_calls import LIST_IS_OPEN, answering, no_calls_yet
from omnigent.harnesses.copilot_native import bridge
from omnigent.inner.executor import InjectionDeliveryAmbiguous
from omnigent.native import mux
from tests.harnesses.copilot_native.copilot_screens import CAPTURED

_BLOCK_EDGE = "╹" + "▀" * 60
_RULE = "─" * 60
_IDLE_STATUS = (
    " ← open sidebar · Interactive · Manual Approval · / commands · ? help        gpt-4.1"
)
_DRAFT_STATUS = " Interactive · Manual Approval · @ files/sessions · # issues        gpt-4.1"
_BUSY_STATUS = " ● Working · 111 B                    ctrl+c interrupt"
_EXIT_STATUS = " ctrl+c again to exit"


def _composer(
    status: str,
    *,
    chat: str = " ● done",
    draft: str = "",
    edge: str = _BLOCK_EDGE,
    mark: str = "❯",
) -> str:
    lines = draft.split("\n")
    if edge == _RULE:
        text = "\n  ".join(lines)
        return f"{chat}\n{_RULE}\n{mark} {text}\n{_RULE}\n{status}\n"
    text = "\n".join(f"┃ {line}" for line in lines)
    return f"{chat}\n╻{'▄' * 39}\n{text}\n{edge}\n{status}\n"


def _beside_a_sidebar(pane: str, width: int, status: str) -> str:
    """Put Copilot's sidebar in front of *pane*, whose last line becomes *status*."""
    lines = [f"{' a session'.ljust(width)}│{line}" for line in pane.splitlines()[:-1]]
    return "\n".join([*lines, status]) + "\n"


_IDLE = _composer(_IDLE_STATUS)
_PLAIN_IDLE = _composer(_IDLE_STATUS, edge=_RULE)
_BUSY = _composer(_BUSY_STATUS)
_DRAFT = _composer(_DRAFT_STATUS, draft="half a sentence")
_EXIT_ARMED = _composer(_EXIT_STATUS)
_COMMAND_QUESTION = f"""\
 ● No Copilot instructions found for this repository. Run /init to generate them.
 ❯ write it                                                  20:49
 ! write a file · awaiting approval
╭{_RULE}╮
│ write a file
│ {_RULE}
│ ╭{_RULE}╮ │
│ │ Set-Content ran.txt one                                 │ │
│ ╰{_RULE}╯ │
│
│ Do you want to run this command?
│
│ ❯ 1. Yes
│   2. Yes, and don't ask again for `Set-Content` in this repo
│   3. No, and tell Copilot what to do differently (Esc to stop)
│
│ ↑/↓ to navigate · enter to select · esc to cancel
╰{_RULE}╯"""
_HOOK_QUESTION = _COMMAND_QUESTION.replace(
    "write a file\n│", "Hook permission request\n│"
).replace("Do you want to run this command?", "Do you want to allow this tool call?")
_TRUST_QUESTION = f"""\
╭{_RULE}╮
│ Confirm folder trust
│ {_RULE}
│ ╭{_RULE}╮ │
│ │ work                                                    │ │
│ ╰{_RULE}╯ │
│ Do you trust the files in this folder?
│
│ ❯ 1. Yes
│   2. Yes, and remember this folder for future sessions
│   3. No (Esc)
│
│ ↑/↓ to navigate · enter to select · esc to cancel
╰{_RULE}╯"""
_NARROW_TRUST_QUESTION = _TRUST_QUESTION.replace("files in this folder", "files in\n│ this folder")
# The key hints are the CLI's; the review names them but holds no screen of the form.
_ASK_USER_FORM = f"""\
╭{_RULE}╮
│ Which color?
│
│ ❯ 1. Yes
│   2. Red
│
│ ↑↓ select · enter submit · esc cancel
╰{_RULE}╯"""
# What a person's own status line can add under Copilot's, or under a question.
_OWN_LINES = f"╭─ main │ b\n{_RULE}\nx"
_STOPPABLE = (
    "own-line-turn",
    "question-own-line",
    "question-own-line-with-a-rule",
    "question-hint-broken-behind-esc",
)
# A full-screen picker: a rule above its key hints, but no composer.
_PICKER = (
    f" Select a model\n ❯ gpt-4.1\n{_RULE}\n ↑/↓ to navigate · enter to select · esc to cancel"
)


class _Cli:
    """A CLI whose Ctrl+C stops a turn, arms the exit when idle, and then quits.

    Enter in a question approves its command, and Ctrl+Q does nothing there, as in the real
    one. Ctrl+Q submits the composer, which has a cursor: Backspace at the start of the text
    ends shell mode.
    """

    def __init__(self, pane: str) -> None:
        self.pane = pane
        self.keys: list[str] = []
        self.approved = False
        self.quit = False
        self.draft = ""
        self.cursor = 0
        self.status: str | None = None
        self.edge = _BLOCK_EDGE
        self.shell_mode = self.ran_a_command = False
        # The sidebar's width, and the status line while it is open and while it has the keys.
        self.sidebar: tuple[int, str, str] | None = None
        self.keys_in_sidebar = self.opened_a_session = self.stuck = False
        self.sent: list[str] = []
        self.frozen = False
        self.on_paste: Callable[[], None] = lambda: None
        self.on_key: Callable[[str], None] = lambda key: None
        self.on_capture: Callable[[], None] = lambda: None
        self.file_list = False
        self.captures_until_open = -1
        self._frame = 0

    def capture(self, _socket: str, _target: str) -> str:
        if self.captures_until_open >= 0:
            self.captures_until_open -= 1
            if self.captures_until_open < 0:
                self.pane = _BUSY
        self.on_capture()
        if self.pane == _BUSY and not self.frozen:
            self._frame += 1
            return self.pane.replace("111 B", f"{self._frame} B")
        return self.pane

    def run(self, argv: list[str], **_options: object) -> object:
        """Stand in for ``subprocess.run`` of the multiplexer."""
        import subprocess

        command, key = argv[3], argv[-1]
        stdout = ""
        if command == "capture-pane":
            stdout = self.capture("", "")
        elif command == "load-buffer":
            self._buffer = Path(key).read_text(encoding="utf-8")[:-1]
        elif command == "paste-buffer":
            if "❯ 1. Yes" not in self.pane and not self.keys_in_sidebar:
                self.type(self._buffer)
            self.on_paste()
        elif command == "send-keys":
            for name in argv[6:]:
                self.press(name)
        return subprocess.CompletedProcess(argv, 0, stdout, "")

    def show(self) -> None:
        status = self.status or (_DRAFT_STATUS if self.draft else _IDLE_STATUS)
        empty = "Execute shell command" if self.shell_mode else ""
        mark = "!" if self.shell_mode else "❯"
        lines = self.draft.count("\n") + 1
        tail = "\n".join(textwrap.wrap(self.draft, 60)[-10:]) if lines == 1 else self.draft
        shown = f"[Paste #1 - {lines} lines]" if lines > 10 else tail
        self.pane = _composer(status, draft=shown or empty, edge=self.edge, mark=mark)
        if self.sidebar:
            width, opened, focused = self.sidebar
            self.pane = _beside_a_sidebar(
                self.pane, width, focused if self.keys_in_sidebar else opened
            )

    def type(self, text: str) -> None:
        self.draft = self.draft[: self.cursor] + text + self.draft[self.cursor :]
        self.cursor += len(text)
        self.show()

    def _edit(self, key: str) -> None:
        before, behind = self.draft[: self.cursor], self.draft[self.cursor :]
        if key == "C-Home":
            self.cursor = 0
        elif key == "C-End":
            self.cursor = len(self.draft)
        elif key == "C-a":
            self.cursor = before.rfind("\n") + 1
        elif key == "C-k" and behind.partition("\n")[0]:
            self.draft = before + "".join(behind.partition("\n")[1:])
            self.show()
        elif key == "BSpace" and before:
            self.draft, self.cursor = before[:-1] + behind, self.cursor - 1
            self.show()
        elif key == "BSpace" and self.shell_mode:
            self.shell_mode = False
            self.show()

    def press(self, key: str) -> None:
        self.on_key(key)
        self.keys.append(key)
        if self.frozen or (self.stuck and key != "C-q"):
            return
        if self.keys_in_sidebar:
            self.opened_a_session = self.opened_a_session or key == "Enter"
            self.keys_in_sidebar = key != "Right"
            self.show()
        elif key == "Enter" and "❯ 1. Yes" in self.pane:
            self.approved = True
        elif key == "C-q" and "❯ 1. Yes" not in self.pane:
            if (
                self.file_list
                and self.cursor == len(self.draft)
                and self.draft.split()[-1][0] in "@#"
                and self.draft[-1] != " "
            ):
                self.file_list = False
            elif self.draft:
                self.ran_a_command = self.ran_a_command or self.shell_mode
                self.sent.append(self.draft.rstrip())
                self.draft, self.cursor = "", 0
                self.pane = _IDLE
                self.captures_until_open = 3
        elif key == "C-c":
            self.quit = self.quit or self.pane == _EXIT_ARMED
            stops = self.pane == _BUSY or "❯ 1. Yes" in self.pane
            self.pane = _IDLE if stops else _EXIT_ARMED
        elif "❯ 1. Yes" not in self.pane:
            self._edit(key)


@pytest.fixture
def bridge_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(bridge, "_BRIDGE_ROOT", tmp_path / "root")
    monkeypatch.setattr(bridge, "_POLL_INTERVAL_S", 0.001)
    monkeypatch.setattr(bridge, "_PASTE_SETTLE_S", 0)
    monkeypatch.setattr(bridge, "_PASTE_COMMIT_TIMEOUT_S", 0.05)
    monkeypatch.setattr(copilot_native_pane, "_TURN_OPENS_S", 0.5)
    monkeypatch.setattr(copilot_native_pane, "send_into_turn", lambda *_args: None)
    folder = tmp_path / "root" / "session"
    bridge.prepare_bridge_files(folder)
    bridge.write_tmux_target(folder, socket_path=Path("sock"), tmux_target="cop:0.0")
    return folder


def _connect(monkeypatch: pytest.MonkeyPatch, pane: str) -> _Cli:
    import subprocess

    cli = _Cli(pane)
    if pane == _PLAIN_IDLE:
        cli.edge = _RULE
    if pane == _DRAFT:
        cli.type("half a sentence")
    monkeypatch.setattr(subprocess, "run", cli.run)
    return cli


@pytest.mark.parametrize(
    ("pane", "keys"),
    [
        (_BUSY, ["C-c"]),
        (_composer(_BUSY_STATUS, draft="see / commands"), ["C-c"]),
        (_composer(_BUSY_STATUS, chat=" ● it says ctrl+c again to exit"), ["C-c"]),
        (_composer(_BUSY_STATUS, edge=_RULE), ["C-c"]),
        (_COMMAND_QUESTION, ["C-c"]),
        (_HOOK_QUESTION, ["C-c"]),
        (_ASK_USER_FORM, ["C-c"]),
        (f" ● Confirm folder trust\n{_COMMAND_QUESTION}", ["C-c"]),
        (_TRUST_QUESTION, []),
        (_NARROW_TRUST_QUESTION, []),
        (_COMMAND_QUESTION.replace("ran.txt one", "'Confirm folder trust.md' 1"), ["C-c"]),
        *((CAPTURED[name][0], ["C-c"]) for name in _STOPPABLE),
        (f"{_TRUST_QUESTION}\n{_OWN_LINES}", []),
        (_IDLE, []),
        (_DRAFT, []),
        (_EXIT_ARMED, []),
        (_composer(_DRAFT_STATUS, chat=" ● ctrl+c interrupt", draft="mine"), []),
        (_composer(_IDLE_STATUS, chat=" ● ctrl+c interrupt", draft="esc to cancel"), []),
    ],
    ids=[
        "turn",
        "turn-draft-quotes-footer",
        "turn-chat-quotes-exit",
        "turn-plain-edge",
        "command-question",
        "hook-question",
        "ask-user-form",
        "question-chat-quotes-trust",
        "trust",
        "trust-narrow",
        "command-quotes-trust",
        *_STOPPABLE,
        "trust-own-lines",
        "idle",
        "draft",
        "exit-armed",
        "draft-chat-quotes-turn",
        "draft-quotes-question",
    ],
)
def test_stop_acts_on_a_turn_or_a_question_only(
    bridge_dir: Path, monkeypatch: pytest.MonkeyPatch, pane: str, keys: list[str]
) -> None:
    monkeypatch.setattr(copilot_native_pane, "_STOP_CONFIRM_S", 0.01)
    cli = _connect(monkeypatch, pane)
    bridge.inject_interrupt(bridge_dir, timeout_s=0.5)
    assert cli.keys == keys


@pytest.mark.parametrize("hint", ["cancel", "clear"])
@pytest.mark.parametrize(("looks", "keys"), [(9, ["C-c", "C-c"]), (1, ["C-c"])])
def test_stop_also_stops_the_turn_behind_the_agents_own_question(
    bridge_dir: Path, monkeypatch: pytest.MonkeyPatch, hint: str, looks: int, keys: list[str]
) -> None:
    """Ctrl+C there cancels the question only; one look can still show a turn that has ended."""
    cli = _connect(monkeypatch, _ASK_USER_FORM.replace("esc cancel", f"esc {hint}"))
    turn = iter([_BUSY] * looks)

    def go_on() -> None:
        if cli.keys == ["C-c"]:
            cli.pane = next(turn, _IDLE)

    cli.on_capture = go_on
    bridge.inject_interrupt(bridge_dir)
    assert cli.keys == keys
    assert not cli.quit and cli.pane == _IDLE


@pytest.mark.parametrize(
    "first",
    [_ASK_USER_FORM, _COMMAND_QUESTION.replace("ran.txt one", "ran.txt two")],
    ids=["the-agents-own", "same-rows"],
)
def test_one_stop_ends_several_open_questions(
    bridge_dir: Path, monkeypatch: pytest.MonkeyPatch, first: str
) -> None:
    cli = _connect(monkeypatch, first)
    # The first Ctrl+C brings the next question, the second one ends the turn.
    rest = {1: _COMMAND_QUESTION, 2: _IDLE}

    def next_question() -> None:
        cli.pane = rest.get(len(cli.keys), cli.pane)

    cli.on_capture = next_question
    bridge.inject_interrupt(bridge_dir)
    assert cli.keys == ["C-c", "C-c"]
    assert not cli.quit and cli.pane == _IDLE


def _write_log(bridge_dir: Path, log: Path, *records: dict[str, object]) -> None:
    lines = [json.dumps({"id": str(at), **record}) for at, record in enumerate(records)]
    log.write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")
    launch = copilot_native_turns._Launch("", "", str(log), 0)
    copilot_native_turns._write_launch(bridge_dir, launch)


def test_stop_ends_a_question_behind_which_the_agents_own_was_hidden(
    bridge_dir: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The first Ctrl+C cancels the hidden one, so the screen stays the same."""
    log = tmp_path / "events.jsonl"
    asks: dict[str, object] = {"type": "assistant.message", "data": {"toolRequests": [{}]}}
    _write_log(bridge_dir, log, asks)
    cli = _connect(monkeypatch, _COMMAND_QUESTION)

    def press(argv: list[str], **options: object) -> object:
        if argv[-1] != "C-c" or cli.keys:
            return cli.run(argv, **options)
        cli.keys.append("C-c")
        _write_log(bridge_dir, log, asks, {"type": "tool.execution_complete", "data": {}})
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(subprocess, "run", press)
    bridge.inject_interrupt(bridge_dir)
    assert cli.keys == ["C-c", "C-c"]
    assert not cli.quit and cli.pane == _IDLE


@pytest.mark.parametrize(
    ("last", "keys"),
    [
        ([{"toolRequests": []}, None], ["C-c"]),
        ([{"toolRequests": [{}]}, None], ["C-c", "C-c"]),
        ([None, {"toolRequests": []}], ["C-c", "C-c"]),
    ],
    ids=["turn-over", "tool-call-follows", "still-writing"],
)
def test_a_turn_that_has_ended_in_the_log_gets_no_second_ctrl_c(
    bridge_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    last: list[dict[str, object] | None],
    keys: list[str],
) -> None:
    """The screen shows the end later, and Ctrl+C would then remove a person's draft."""
    records = [
        {"type": "assistant.message", "data": data}
        if data is not None
        else {"type": "assistant.turn_end", "data": {}}
        for data in last
    ]
    _write_log(bridge_dir, tmp_path / "events.jsonl", *records)
    cli = _connect(monkeypatch, _ASK_USER_FORM)
    turn = iter([_BUSY] * 9)

    def go_on() -> None:
        if cli.keys == ["C-c"]:
            cli.pane = next(turn, _IDLE)

    cli.on_capture = go_on
    bridge.inject_interrupt(bridge_dir)
    assert cli.keys == keys


@pytest.mark.parametrize(
    ("ends_after_s", "keys"),
    [(0.1, ["C-c"]), (None, ["C-c", "C-c"])],
    ids=["turn-ends-soon", "turn-goes-on"],
)
def test_stop_keeps_a_draft_when_the_turn_ends_behind_the_cancelled_question(
    bridge_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    ends_after_s: float | None,
    keys: list[str],
) -> None:
    """The screen and the log still show the turn, and Ctrl+C at its end removes the draft."""
    monkeypatch.setattr(copilot_native_pane, "_STOP_CONFIRM_S", 0.2)
    monkeypatch.setattr(copilot_native_pane, "_SCREEN_S", 0.4)
    cli = _connect(monkeypatch, _ASK_USER_FORM)
    cancelled: list[float] = []

    def go_on() -> None:
        if cli.keys == ["C-c"]:
            cancelled.append(time.monotonic())
            over = ends_after_s is not None and time.monotonic() - cancelled[0] >= ends_after_s
            status = _DRAFT_STATUS if over else _BUSY_STATUS
            cli.pane = _composer(status, draft="half a sentence")

    cli.on_capture = go_on
    bridge.inject_interrupt(bridge_dir)
    assert cli.keys == keys


_OWN_EDGE = f"MY LINE\n{_BLOCK_EDGE}\nbranch main"


@pytest.mark.parametrize(
    ("edge", "own"),
    [
        pytest.param(_BLOCK_EDGE, _OWN_EDGE, id="an-edge"),
        pytest.param(_RULE, _OWN_EDGE, id="an-edge-under-a-plain-composer"),
        pytest.param(_BLOCK_EDGE, f"╻▄▄▄▄\n┃ {{}}\n{_BLOCK_EDGE}\nx", id="a-box"),
        pytest.param(_RULE, f"{_RULE}\n❯ {{}}\n{_RULE}\nx", id="a-plain-box"),
    ],
)
@pytest.mark.parametrize("lost", [True, False], ids=["swallowed", "arrives"])
def test_a_status_line_that_draws_an_input_box_is_not_taken_for_it(
    bridge_dir: Path, monkeypatch: pytest.MonkeyPatch, edge: str, own: str, lost: bool
) -> None:
    monkeypatch.setattr(copilot_native_pane, "_COMPOSER_S", 0.05)
    cli = _connect(monkeypatch, _IDLE)
    cli.edge = edge
    looks = iter(range(10**9))

    def draw(text: str) -> None:
        cli.status = f"{_IDLE_STATUS}\n{own.format(text)}"
        cli.show()

    def change() -> None:
        # What the person's own box holds changes, as a clock does.
        if "{}" in own and cli.status and cli.draft == "":
            draw(str(next(looks)))

    def paste() -> None:
        if lost:
            cli.draft, cli.cursor = "", 0
            cli.on_capture = change
        draw("")

    draw("")
    cli.on_paste = paste
    if lost:
        with pytest.raises(RuntimeError, match=r"not sent: .*did not accept it"):
            bridge.inject_user_message(bridge_dir, content="please go on")
        assert cli.sent == [] and "C-q" not in cli.keys
    else:
        bridge.inject_user_message(bridge_dir, content="please go on")
        assert cli.sent == ["please go on"]


@pytest.mark.parametrize("pane", [_BUSY, _COMMAND_QUESTION], ids=["turn", "question"])
def test_repeated_and_simultaneous_stops_send_one_ctrl_c(
    bridge_dir: Path, monkeypatch: pytest.MonkeyPatch, pane: str
) -> None:
    cli = _connect(monkeypatch, pane)
    clicks = [
        threading.Thread(target=bridge.inject_interrupt, args=(bridge_dir,)) for _ in range(5)
    ]
    for click in clicks:
        click.start()
    for click in clicks:
        click.join()
    bridge.inject_interrupt(bridge_dir)
    assert cli.keys == ["C-c"]

    # The same screen later, such as the same question asked again, can be stopped again.
    cli.pane = pane
    bridge.inject_interrupt(bridge_dir)
    assert cli.keys == ["C-c", "C-c"]
    assert not cli.quit


def test_stops_do_not_pile_up_in_a_cli_that_reads_no_keys(
    bridge_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(copilot_native_pane, "_STOP_CONFIRM_S", 0.01)
    cli = _connect(monkeypatch, _BUSY)
    cli.frozen = True
    for _ in range(3):
        bridge.inject_interrupt(bridge_dir)
    assert cli.keys == ["C-c"]


def test_stop_reports_a_terminal_it_cannot_read(
    bridge_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cli = _connect(monkeypatch, "")
    with pytest.raises(RuntimeError, match="nothing was stopped"):
        bridge.inject_interrupt(bridge_dir)
    assert cli.keys == []


def test_kill_session_ends_the_terminal(bridge_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[tuple[str, ...]] = []
    monkeypatch.setattr(bridge, "_run_tmux", lambda _s, *args: sent.append(args))
    bridge.kill_session(bridge_dir, timeout_s=0.5)
    assert sent == [("kill-session", "-t", "cop:0.0")]


@pytest.mark.parametrize(
    "pane",
    [_IDLE, _DRAFT, _BUSY, _EXIT_ARMED, _PLAIN_IDLE],
    ids=["idle", "draft", "turn", "exit-armed", "plain-edge"],
)
@pytest.mark.parametrize(
    "content",
    ["please go on", "\n".join(["line"] * 14), "a\n ▄▄▄▄", "❯", f"a\n{_RULE}", "┃ a │ b"],
    ids=["short", "long", "blocks", "mark", "rule", "borders"],
)
def test_a_message_reaches_the_composer(
    bridge_dir: Path, monkeypatch: pytest.MonkeyPatch, pane: str, content: str
) -> None:
    cli = _connect(monkeypatch, pane)
    bridge.inject_user_message(bridge_dir, content=content)
    assert [text.splitlines() for text in cli.sent] == [content.splitlines()]


def test_a_message_whose_first_command_finds_no_port_is_typed_once(
    bridge_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cli = _connect(monkeypatch, _IDLE)
    commands: list[str] = []

    def run(argv: list[str], **options: object) -> object:
        commands.append(argv[3])
        if len(commands) > 1:
            return cli.run(argv, **options)
        # psmux fails ``has-session`` without a word.
        error = "" if argv[3] == "has-session" else "psmux: in use. (os error 10048)"
        return subprocess.CompletedProcess(argv, 1, "", error)

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(mux, "_HOST_MUX_IS_WINDOWS", True)
    monkeypatch.setattr(mux, "MUX_CONNECT_WAITS_S", (0,))

    bridge.inject_user_message(bridge_dir, content="write it")

    assert commands[0] == commands[1]
    assert cli.sent == ["write it"]


def test_a_command_that_opens_no_turn_is_not_waited_for(
    bridge_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cli = _connect(monkeypatch, _IDLE)
    bridge.inject_user_message(bridge_dir, content="/model m2", opens_turn=False)
    assert cli.sent == ["/model m2"]
    # The CLI opens its turn a few looks after the Enter, and nobody looked.
    assert cli.pane == _IDLE


@pytest.mark.parametrize(
    ("content", "typed"),
    [
        ("!whoami", "\u200b!whoami"),
        (" \n !whoami", "\u200b \n !whoami"),
        ("& fix the bug", "\u200b& fix the bug"),
        ("/compact", "/compact"),
        ("wow!", "wow!"),
    ],
)
def test_a_message_is_no_shell_command_and_no_cloud_task(
    bridge_dir: Path, monkeypatch: pytest.MonkeyPatch, content: str, typed: str
) -> None:
    cli = _connect(monkeypatch, _IDLE)
    bridge.inject_user_message(bridge_dir, content=content)
    assert [text.rstrip("\n") for text in cli.sent] == [typed]
    assert bridge._submit_needle(typed) == bridge._submit_needle(content)


def test_a_control_character_does_not_hide_a_shell_command(
    bridge_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cli = _connect(monkeypatch, _IDLE)
    bridge.inject_user_message(bridge_dir, content="\x01 !whoami")
    assert [text.rstrip("\n") for text in cli.sent] == ["\u200b !whoami"]


@pytest.mark.parametrize(
    ("content", "reason"),
    [
        ("/autopilot on", "/autopilot .* Type it there"),
        (" \n/AUTOPILOT fix the bug", "/autopilot .* Type it there"),
        ("/goal ship it", "/goal turns Autopilot on. Set the goal with Goal"),
        (" \n/GOAL", "/goal turns Autopilot on"),
    ],
)
def test_a_command_that_turns_autopilot_on_is_not_sent(
    bridge_dir: Path, monkeypatch: pytest.MonkeyPatch, content: str, reason: str
) -> None:
    cli = _connect(monkeypatch, _IDLE)
    with pytest.raises(RuntimeError, match=f"was not sent: {reason}"):
        bridge.inject_user_message(bridge_dir, content=content)
    assert cli.sent == []


# Captured from Copilot 1.0.129: columns, status line, and whether shell mode is on.
_SCREENS = [
    (45, "Shell · Manual Approval  · esc exit gpt-4.1", True),
    (45, "Interactive · Manual Approval · / … gpt-4.1", False),
    (45, "◉ Working ctrl+c interrupt", True),
    (45, "◎ Working ctrl+c interrupt", False),
    (78, "Shell · Manual Approval · / commands           · esc exit shell mode gpt-4.1", True),
    (78, "Interactive · Manual Approval · / commands · ? help · tab next tab   gpt-4.1", False),
    (78, "● Working ctrl+c interrupt", True),
    (78, "○ Working ctrl+c interrupt", False),
    (80, "← open sidebar · Shell · Manual Approval · / co… · esc exit shell mode gpt-4.1", True),
    (80, "← open sidebar · Interactive · Manual Approval · / commands            gpt-4.1", False),
    (80, "Shell · Manual Approval · ◉ Working ctrl+c interrupt                   gpt-4.1", True),
    (80, "◉ Working ctrl+c interrupt                                             gpt-4.1", False),
    (
        120,
        "← open sidebar · Shell · Manual Approval · / commands · ? help · tab next tab"
        " · esc exit shell mode" + " " * 12 + "gpt-4.1",
        True,
    ),
    (
        120,
        "← open sidebar · Interactive · Manual Approval · / commands · ? help · tab next tab"
        + " " * 28
        + "gpt-4.1",
        False,
    ),
    (
        120,
        "Shell · Manual Approval · ◉ Working ctrl+c interrupt" + " " * 59 + "gpt-4.1",
        True,
    ),
    (
        120,
        "◎ Working ctrl+c interrupt" + " " * 85 + "gpt-4.1",
        False,
    ),
]


@pytest.mark.parametrize(("columns", "status", "shell_mode"), _SCREENS)
@pytest.mark.parametrize(
    "content",
    ["please go on", "wow! go on!", "one\ntwo\nthree", "Skriv på svenska: åäö"],
    ids=["text", "exclamation", "lines", "swedish"],
)
def test_a_message_never_runs_as_a_shell_command(
    bridge_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    columns: int,
    status: str,
    shell_mode: bool,
    content: str,
) -> None:
    assert len(status) <= columns
    cli = _connect(monkeypatch, _IDLE)
    cli.status, cli.shell_mode = status, shell_mode
    cli.show()
    bridge.inject_user_message(bridge_dir, content=content, timeout_s=0.05)
    assert cli.sent == [content]
    assert not cli.ran_a_command


@pytest.mark.parametrize(
    "content", ["path is C:\\temp\\", "one\ntwo \\\\srv\\x\\", "\\"], ids=["path", "lines", "only"]
)
def test_a_message_that_ends_with_a_backslash_is_sent(
    bridge_dir: Path, monkeypatch: pytest.MonkeyPatch, content: str
) -> None:
    cli = _connect(monkeypatch, _IDLE)
    bridge.inject_user_message(bridge_dir, content=content)
    bridge.inject_user_message(bridge_dir, content="next")
    assert cli.sent == [content, "next"]


@pytest.mark.parametrize("shell_mode", [False, True])
@pytest.mark.parametrize("lines", [1, 2, 25])
def test_nothing_of_a_draft_goes_along_with_a_message(
    bridge_dir: Path, monkeypatch: pytest.MonkeyPatch, lines: int, shell_mode: bool
) -> None:
    cli = _connect(monkeypatch, _IDLE)
    cli.shell_mode = shell_mode
    cli.type("\n".join(["draft"] * lines))
    cli.cursor = 0
    bridge.inject_user_message(bridge_dir, content="please go on")
    assert cli.sent == ["please go on"]
    assert not cli.ran_a_command


# Captured from Copilot 1.0.129 at 120, 100 (without colors) and 70 columns.
_SIDEBARS = [
    (
        36,
        " " * 36 + "│ ← use sidebar · → close sidebar · ? sidebar help" + " " * 26 + "gpt-4.1",
        " ↑/↓ · enter open · x close · n new │ → focus timeline · ? sidebar help      gpt-4.1",
    ),
    (
        36,
        " " * 36 + "│ Interactive · Manual Approval · @ files/sessions · # issues      gpt-4.1",
        " ↑/↓ · enter open · x close · n new │ ◎ Working ctrl+c interrupt             gpt-4.1",
    ),
    (
        30,
        " " * 30 + "│ ← use sidebar · → close sidebar · ? sidebar help" + " " * 12 + "gpt-4.1",
        " enter · x close · n new      │ ○ Working ctrl+c interrupt",
    ),
    (
        28,
        " " * 28 + "│ ← use sidebar · → close sidebar gpt-4.1",
        " enter · x close · n new    │ → focus timeline" + " " * 16 + "gpt-4.1",
    ),
]


@pytest.mark.parametrize(("pane", "text", "has_the_keys"), CAPTURED.values(), ids=CAPTURED)
def test_a_captured_screen_is_read(pane: str, text: str | None, has_the_keys: bool) -> None:
    composer = copilot_native_pane._composer(pane)
    is_list = copilot_native_pane._shows_the_queue(pane)
    assert is_list == ("Queued messages" in pane or "item queued" in pane)
    assert copilot_native_pane._question_open(pane, bridge) == (text is None and not is_list)
    if text is None:
        assert composer is None
    else:
        assert composer is not None
        assert (composer.text, composer.has_the_keys) == (text, has_the_keys)
        assert copilot_native_pane._turn_open(pane) == ("Working" in pane)


def test_a_blank_line_beside_the_sidebar_is_no_edge() -> None:
    pane = _composer(_DRAFT_STATUS, draft="one\n\ntwo", edge=_RULE)
    composer = copilot_native_pane._composer(_beside_a_sidebar(pane, 36, " " * 36 + "│ gpt-4.1"))
    assert composer is not None
    assert composer.text == "one\n\ntwo"


def test_a_message_arrives_in_a_composer_drawn_in_an_unknown_form(
    bridge_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cli = _connect(monkeypatch, _IDLE)
    cli.type("a draft")
    capture = cli.capture
    cli.capture = lambda *target: capture(*target).replace("╻", "?")  # type: ignore[method-assign]
    composer = copilot_native_pane._composer(cli.capture("", ""))
    assert composer is not None
    assert composer.text is None
    bridge.inject_user_message(bridge_dir, content="please go on")
    assert cli.sent == ["please go on"]


@pytest.mark.parametrize("sidebar", _SIDEBARS)
@pytest.mark.parametrize("keys_in_sidebar", [False, True])
def test_a_message_arrives_while_the_sidebar_is_open(
    bridge_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    sidebar: tuple[int, str, str],
    keys_in_sidebar: bool,
) -> None:
    cli = _connect(monkeypatch, _IDLE)
    cli.sidebar, cli.keys_in_sidebar = sidebar, keys_in_sidebar
    cli.show()
    bridge.inject_user_message(bridge_dir, content="please go on")
    assert cli.sent == ["please go on"]
    assert not cli.opened_a_session
    # An empty composer is not cleared, and Right would close a sidebar without the keys.
    assert cli.keys.count("C-End") == 0
    assert cli.keys.count("Right") == keys_in_sidebar


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"keys_in_sidebar": True, "frozen": True}, "sidebar is selected"),
        ({"draft": "left behind", "stuck": True}, "Delete the text in GitHub Copilot's input box"),
    ],
    ids=["keys-stay-in-the-sidebar", "draft-stays"],
)
def test_a_message_that_would_not_arrive_alone_is_not_sent(
    bridge_dir: Path, monkeypatch: pytest.MonkeyPatch, change: dict[str, object], reason: str
) -> None:
    monkeypatch.setattr(bridge, "_TMUX_READY_TIMEOUT_S", 0.05)
    monkeypatch.setattr(copilot_native_pane, "_COMPOSER_S", 0.05)
    cli = _connect(monkeypatch, _IDLE)
    cli.sidebar = _SIDEBARS[0]
    for name, value in change.items():
        setattr(cli, name, value)
    cli.show()
    with pytest.raises(RuntimeError, match=f"not sent: .*{reason}"):
        bridge.inject_user_message(bridge_dir, content="please go on", timeout_s=0.05)
    assert "C-q" not in cli.keys
    assert cli.sent == []


@pytest.mark.parametrize("seen", [False, True])
def test_a_message_whose_paste_met_a_question_is_typed_again(
    bridge_dir: Path, monkeypatch: pytest.MonkeyPatch, seen: bool
) -> None:
    monkeypatch.setattr(copilot_native_pane, "_COMPOSER_S", 0.05)
    cli = _connect(monkeypatch, _IDLE)

    def lose() -> None:
        cli.on_paste = lambda: None
        cli.draft, cli.cursor = "", 0
        cli.show()
        if seen:
            composer, cli.pane = cli.pane, _COMMAND_QUESTION

            def answer_soon() -> None:
                cli.on_capture = lambda: None
                threading.Timer(0.1, setattr, (cli, "pane", composer)).start()

            cli.on_capture = answer_soon

    cli.on_paste = lose
    bridge.inject_user_message(bridge_dir, content="please go on")
    assert cli.sent == ["please go on"]
    assert not cli.approved


@pytest.mark.parametrize("content", ["please go on", "\n".join(["line"] * 14)])
def test_only_the_message_itself_is_sent_after_a_question(
    bridge_dir: Path, monkeypatch: pytest.MonkeyPatch, content: str
) -> None:
    cli = _connect(monkeypatch, _IDLE)

    def ask() -> None:
        cli.pane = _COMMAND_QUESTION

        def answer_and_type() -> None:
            cli.on_capture = lambda: None
            cli.draft, cli.cursor = "mine", 4
            threading.Timer(0.1, cli.show).start()

        cli.on_capture = answer_and_type

    cli.on_paste = ask
    with pytest.raises(RuntimeError, match="asked a question while it was typed"):
        bridge.inject_user_message(bridge_dir, content=content)
    assert (cli.sent, cli.approved) == ([], False)


def test_a_paste_that_a_question_took_is_not_waited_for(
    bridge_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The wait for the text on the screen is long, and the question is gone by its end.
    monkeypatch.setattr(bridge, "_PASTE_COMMIT_TIMEOUT_S", 30)
    monkeypatch.setattr(copilot_native_pane, "_COMPOSER_S", 30)
    cli = _connect(monkeypatch, _IDLE)

    def ask() -> None:
        cli.on_paste = lambda: None
        cli.draft, cli.cursor, cli.pane = "", 0, _COMMAND_QUESTION
        looks = iter(range(3))
        cli.on_capture = lambda: None if next(looks, None) is not None else cli.show()

    cli.on_paste = ask
    began = time.monotonic()
    bridge.inject_user_message(bridge_dir, content="please go on", opens_turn=False)
    assert cli.sent == ["please go on"]
    assert time.monotonic() - began < 15


@pytest.mark.parametrize(("questions", "arrives"), [(5, True), (6, False)])
def test_a_message_is_typed_again_while_questions_keep_taking_it(
    bridge_dir: Path, monkeypatch: pytest.MonkeyPatch, questions: int, arrives: bool
) -> None:
    cli = _connect(monkeypatch, _IDLE)
    asked: list[str] = []

    def ask() -> None:
        if len(asked) == questions:
            return
        asked.append(cli.draft)
        cli.draft, cli.cursor, cli.pane = "", 0, _COMMAND_QUESTION
        looks = iter(range(3))
        cli.on_capture = lambda: None if next(looks, None) is not None else cli.show()

    cli.on_paste = ask
    if arrives:
        bridge.inject_user_message(bridge_dir, content="please go on", opens_turn=False)
    else:
        with pytest.raises(RuntimeError, match="asked a question while it was typed"):
            bridge.inject_user_message(bridge_dir, content="please go on")
    assert cli.sent == ["please go on"] * arrives
    assert asked == ["please go on"] * questions
    assert not cli.approved


def test_a_paste_that_went_elsewhere_is_not_reported_as_sent(
    bridge_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(copilot_native_pane, "_COMPOSER_S", 0.05)
    cli = _connect(monkeypatch, _IDLE)

    def lose() -> None:
        cli.draft, cli.cursor = "", 0
        cli.show()

    cli.on_paste = lose
    with pytest.raises(RuntimeError, match=r"not sent: .*did not accept it"):
        bridge.inject_user_message(bridge_dir, content="please go on")
    assert "C-q" not in cli.keys


def _fail_captures(cli: _Cli, count: int) -> None:
    """Let *count* looks at the terminal behind the paste fail."""
    capture, failed = cli.capture, 0

    def run(socket: str, target: str) -> str:
        nonlocal failed
        if cli.draft and failed < count:
            failed += 1
            return ""
        return capture(socket, target)

    cli.capture = run  # type: ignore[method-assign]


@pytest.mark.parametrize("lines", [1, 2, 30])
def test_a_message_that_was_not_sent_goes_out_once_when_sent_again(
    bridge_dir: Path, monkeypatch: pytest.MonkeyPatch, lines: int
) -> None:
    monkeypatch.setattr(bridge, "_TMUX_READY_TIMEOUT_S", 0.05)
    content = "\n".join(f"line {number}" for number in range(lines))
    cli = _connect(monkeypatch, _IDLE)
    readable = cli.capture
    _fail_captures(cli, 10**9)
    with pytest.raises(RuntimeError, match="could not be read"):
        bridge.inject_user_message(bridge_dir, content=content)
    assert "C-q" not in cli.keys
    cli.capture = readable  # type: ignore[method-assign]
    bridge.inject_user_message(bridge_dir, content=content)
    assert cli.sent == [content]


def test_a_failed_look_is_no_question(bridge_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    content = "\n".join(["line"] * 30)
    cli = _connect(monkeypatch, _IDLE)
    _fail_captures(cli, 1)
    bridge.inject_user_message(bridge_dir, content=content)
    assert cli.sent == [content]


@pytest.mark.parametrize(
    "question",
    [
        _COMMAND_QUESTION,
        _HOOK_QUESTION,
        _ASK_USER_FORM,
        _TRUST_QUESTION,
        _PICKER,
        "Loading",
        # Enter there would approve the command: a rule under the question is no composer.
        f"{_COMMAND_QUESTION}\n{_OWN_LINES}",
        _beside_a_sidebar(f"{_COMMAND_QUESTION}\n\n", 36, " " * 36 + "│"),
    ],
    ids=["command", "hook", "ask-user", "trust", "picker", "none", "own-lines", "sidebar"],
)
def test_a_message_never_answers_a_question(
    bridge_dir: Path, monkeypatch: pytest.MonkeyPatch, question: str
) -> None:
    monkeypatch.setattr(bridge, "_TMUX_READY_TIMEOUT_S", 0.05)
    cli = _connect(monkeypatch, question)
    with pytest.raises(RuntimeError, match="not sent: GitHub Copilot"):
        bridge.inject_user_message(bridge_dir, content="please do NOT run it", timeout_s=0.05)
    assert cli.keys == []
    assert not cli.approved


@pytest.mark.parametrize("draft", ["", "half a sentence"])
def test_a_message_ends_the_normal_mode_of_the_vim_keys(
    bridge_dir: Path, monkeypatch: pytest.MonkeyPatch, draft: str
) -> None:
    cli = _connect(monkeypatch, _IDLE)
    cli.status = f" -- NORMAL -- ·{_IDLE_STATUS}"
    cli.type(draft)

    def insert(key: str) -> None:
        if key == "i":
            cli.status = f" -- INSERT -- ·{_IDLE_STATUS}"
            cli.show()

    cli.on_key = insert
    bridge.inject_user_message(bridge_dir, content="please go on", opens_turn=False)
    assert cli.sent == ["please go on"]
    assert cli.keys.count("i") == 1


def test_a_normal_mode_that_stays_is_named_with_the_key_to_press(
    bridge_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(copilot_native_pane, "_SCREEN_S", 0.02)
    cli = _connect(monkeypatch, _composer(f" -- NORMAL -- ·{_IDLE_STATUS}"))
    with pytest.raises(RuntimeError, match=r"vim keys .* Press i in its terminal"):
        bridge.inject_user_message(bridge_dir, content="please go on")
    assert "i" in cli.keys and "C-q" not in cli.keys and cli.draft == ""


def test_a_message_waits_until_the_question_is_answered(
    bridge_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cli = _connect(monkeypatch, _COMMAND_QUESTION)
    answer = threading.Timer(0.3, setattr, (cli, "pane", _IDLE))
    answer.start()
    bridge.inject_user_message(bridge_dir, content="please go on", timeout_s=0.05)
    answer.join()
    assert cli.sent == ["please go on"]
    assert not cli.approved


# The composer shows ten lines, so the start of this one is not on the screen.
_PARAGRAPH = " ".join(f"word{number}" for number in range(300))


@pytest.mark.parametrize(
    ("content", "kept", "error"),
    [
        ("please go on", True, None),
        ("please go on", False, "asked a question while it was typed"),
        ("\n".join(["line"] * 14), True, None),
        ("\n".join(["line"] * 14), False, "asked a question while it was typed"),
        (_PARAGRAPH, True, None),
        (_PARAGRAPH, False, "asked a question while it was typed"),
        ("please go on", None, "Copilot waits for an answer in its terminal"),
    ],
    ids=[
        "draft-kept",
        "paste-lost",
        "long-draft-kept",
        "long-paste-lost",
        "paragraph-kept",
        "paragraph-lost",
        "never-answered",
    ],
)
def test_a_question_that_opens_after_the_paste_gets_no_enter(
    bridge_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    content: str,
    kept: bool | None,
    error: str | None,
) -> None:
    monkeypatch.setattr(bridge, "_TMUX_READY_TIMEOUT_S", 0.5)
    cli = _connect(monkeypatch, _IDLE)

    def ask() -> None:
        composer = cli.pane if kept else _IDLE
        cli.pane = _COMMAND_QUESTION

        def answer_soon() -> None:
            cli.on_capture = lambda: None
            threading.Timer(0.2, setattr, (cli, "pane", composer)).start()

        # Not before someone has looked, however slow the machine is.
        if kept is not None:
            cli.on_capture = answer_soon

    cli.on_paste = ask
    if error is None:
        bridge.inject_user_message(bridge_dir, content=content)
        assert cli.sent == [content]
    else:
        with pytest.raises(RuntimeError, match=error):
            bridge.inject_user_message(bridge_dir, content=content)
        assert cli.sent == []
        assert "C-q" not in cli.keys
    assert not cli.approved


@pytest.mark.parametrize("key", ["C-Home", "BSpace", "C-q"])
def test_a_question_that_opens_behind_the_last_look_is_not_answered(
    bridge_dir: Path, monkeypatch: pytest.MonkeyPatch, key: str
) -> None:
    cli = _connect(monkeypatch, _IDLE)

    def ask(pressed: str) -> None:
        if pressed == key and cli.draft:
            cli.on_key = lambda _key: None
            composer, cli.pane = cli.pane, _COMMAND_QUESTION

            def answer_soon() -> None:
                cli.on_capture = lambda: None
                threading.Timer(0.2, setattr, (cli, "pane", composer)).start()

            cli.on_capture = answer_soon

    cli.on_key = ask
    bridge.inject_user_message(bridge_dir, content="please do NOT run it")
    assert not cli.approved
    assert cli.sent == ["please do NOT run it"]


def test_a_message_does_not_wait_for_ever_for_an_earlier_one(
    bridge_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(bridge, "_TMUX_READY_TIMEOUT_S", 0.05)
    cli = _connect(monkeypatch, _IDLE)
    failures: list[BaseException] = []

    def send() -> None:
        try:
            bridge.inject_user_message(bridge_dir, content="next")
        except RuntimeError as error:
            failures.append(error)

    with copilot_native_pane._typing[bridge_dir]:
        sender = threading.Thread(target=send)
        sender.start()
        sender.join(5)
    assert "busy with an earlier message" in str(failures[0])
    assert cli.keys == []


def test_a_question_that_nobody_answers_is_reported(
    bridge_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(bridge, "_TMUX_READY_TIMEOUT_S", 0.05)
    cli = _connect(monkeypatch, _IDLE)

    def ask(pressed: str) -> None:
        if pressed == "C-Home":
            cli.pane = _COMMAND_QUESTION

    cli.on_key = ask
    # The runner sends a message again after any other error, and this one may have arrived.
    with pytest.raises(InjectionDeliveryAmbiguous, match="waits for an answer"):
        bridge.inject_user_message(bridge_dir, content="please go on")
    assert not cli.approved
    assert cli.sent == []


@pytest.mark.parametrize(
    ("pane", "content", "into_the_turn"),
    [(_BUSY, "go on", True), (_BUSY, "/model m2", False), (_IDLE, "go on", False)],
    ids=["turn", "command", "idle"],
)
def test_a_message_during_a_turn_is_sent_into_it(
    bridge_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    pane: str,
    content: str,
    into_the_turn: bool,
) -> None:
    cli = _connect(monkeypatch, pane)
    cli.status = _BUSY_STATUS if pane == _BUSY else None
    sent: list[Path] = []
    monkeypatch.setattr(
        copilot_native_pane, "send_into_turn", lambda folder, *_args: sent.append(folder)
    )
    bridge.inject_user_message(bridge_dir, content=content)
    assert cli.sent == [content]
    assert sent == [bridge_dir] * into_the_turn


def test_the_submit_key_is_not_repeated_on_a_slow_screen(
    bridge_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # In an empty composer a second Ctrl+Q would open the list of queued messages.
    cli = _connect(monkeypatch, _BUSY)
    capture, stale = cli.capture, [0, ""]

    def slowly(*target: str) -> str:
        if not cli.sent:
            stale[1] = capture(*target)
        elif int(stale[0]) < 20:
            stale[0] = int(stale[0]) + 1
            return str(stale[1])
        return capture(*target)

    cli.capture = slowly  # type: ignore[method-assign]
    bridge.inject_user_message(bridge_dir, content="please go on")
    assert cli.sent == ["please go on"]
    assert cli.keys.count("C-q") == 1


@pytest.mark.parametrize("closes_itself", [True, False])
def test_stop_ends_the_turn_behind_the_list_of_queued_messages(
    bridge_dir: Path, monkeypatch: pytest.MonkeyPatch, closes_itself: bool
) -> None:
    monkeypatch.setattr(copilot_native_pane, "_QUEUE_CLOSES_S", 0.3)
    cli = _connect(monkeypatch, _BUSY)
    cli.pane = CAPTURED["list-of-queued-messages"][0]
    if closes_itself:
        threading.Timer(0.1, setattr, (cli, "pane", _BUSY)).start()

    def close(key: str) -> None:
        if key == "Escape":
            cli.pane = _BUSY

    cli.on_key = close
    bridge.inject_interrupt(bridge_dir)
    assert cli.keys == (["C-c"] if closes_itself else ["Escape", "C-c"])


def test_a_message_closes_a_list_that_was_left_open(
    bridge_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    no_calls_yet(bridge_dir)
    monkeypatch.setattr(copilot_native_pane, "_SCREEN_S", 0.01)
    cli = _connect(monkeypatch, _IDLE)
    cli.pane = CAPTURED["list-of-queued-messages"][0]

    def close(key: str) -> None:
        if key == "Escape":
            cli.show()

    cli.on_key = close
    bridge.inject_user_message(bridge_dir, content="please go on")
    assert cli.sent == ["please go on"]
    assert cli.keys.count("Escape") == 1


def test_a_list_left_open_gets_no_escape_while_a_question_can_come(
    bridge_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A question over the list would take the key as its no.
    no_calls_yet(bridge_dir)
    with answering(bridge_dir, "preToolUse", {"toolName": "ask_user", "toolCallId": "1"}, {}):
        pass
    monkeypatch.setattr(bridge, "_TMUX_READY_TIMEOUT_S", 0.05)
    cli = _connect(monkeypatch, _IDLE)
    cli.pane = CAPTURED["list-of-queued-messages"][0]
    with pytest.raises(RuntimeError, match="list of queued messages"):
        bridge.inject_user_message(bridge_dir, content="please go on")
    assert "Escape" not in cli.keys
    assert not (bridge_dir / LIST_IS_OPEN).exists()


_LOW_SCREEN = [
    "Queued (3) ctrl+q to manage",
    " └ one",
    " └ two",
    " ~/work",
    "╻▄▄▄▄▄▄▄▄▄▄▄▄",
    "┃ {draft}",
    "╹▀▀▀▀▀▀▀▀▀▀▀▀",
]


@pytest.mark.parametrize("cut", [6, 7], ids=["edge-gone", "status-gone"])
@pytest.mark.parametrize("draft", ["", "half a sentence"])
def test_a_composer_at_the_end_of_a_low_screen_is_read(cut: int, draft: str) -> None:
    screen = "\n".join(_LOW_SCREEN[:cut]).format(draft=draft)
    composer = copilot_native_pane._composer(screen)
    assert composer is not None
    assert (composer.text, composer.has_the_keys) == (draft, True)
    # Messages wait only while a turn is open, so Stop finds it.
    assert copilot_native_pane._stoppable(screen, bridge)
    # Also when their number has left a still lower screen.
    assert copilot_native_pane._stoppable(screen.partition("\n")[2], bridge)


def test_stop_says_when_a_low_terminal_does_not_show_whether_copilot_works(
    bridge_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cli = _connect(monkeypatch, "\n".join(_LOW_SCREEN[3:]).format(draft=""))
    with pytest.raises(RuntimeError, match="Make the terminal higher"):
        bridge.inject_interrupt(bridge_dir)
    assert cli.keys == []


@pytest.mark.parametrize("cut", [4, 5])
def test_a_low_screen_without_a_composer_has_none(cut: int) -> None:
    assert copilot_native_pane._composer("\n".join(_LOW_SCREEN[:cut])) is None


def test_a_command_that_opens_a_page_is_not_waited_for(
    bridge_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cli = _connect(monkeypatch, _IDLE)

    def open_page() -> None:
        if cli.sent:
            cli.pane = _PICKER

    cli.on_capture = open_page
    bridge.inject_user_message(bridge_dir, content="/model", opens_turn=False)
    assert cli.sent == ["/model"]


def _stop(bridge_dir: Path) -> None:
    """Click Stop as the runner does: from another thread than the one that types."""
    click = threading.Thread(target=bridge.inject_interrupt, args=(bridge_dir,))
    click.start()
    click.join()


@pytest.mark.parametrize("pane", [_IDLE, _BUSY], ids=["idle", "during-a-turn"])
@pytest.mark.parametrize("clicks", [1, 5])
@pytest.mark.parametrize("key", ["C-a", "C-k", "paste", "C-q"])
def test_a_stop_while_a_message_is_typed_is_kept(
    bridge_dir: Path, monkeypatch: pytest.MonkeyPatch, pane: str, clicks: int, key: str
) -> None:
    cli = _connect(monkeypatch, pane)

    def stop(pressed: str = "paste") -> None:
        if pressed == key:
            cli.on_key = lambda _key: None
            cli.on_paste = lambda: None
            for _ in range(clicks):
                _stop(bridge_dir)

    cli.on_key, cli.on_paste = stop, stop
    bridge.inject_user_message(bridge_dir, content="a long job")
    assert cli.sent == ["a long job"]
    assert (cli.pane, cli.draft, cli.quit) == (_IDLE, "", False)

    # The next message is not stopped, and carries nothing of the first.
    cli.sent.clear()
    bridge.inject_user_message(bridge_dir, content="next")
    assert cli.sent == ["next"]
    assert cli.pane == _BUSY


def test_a_stop_while_the_first_message_waits_for_the_start_is_kept(
    bridge_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cli = _connect(monkeypatch, _IDLE)
    assert bridge.wait_for_ready(bridge_dir, timeout_s=0.05)
    _stop(bridge_dir)
    bridge.inject_user_message(bridge_dir, content="a long job")
    assert cli.pane == _IDLE
    bridge.inject_user_message(bridge_dir, content="next")
    assert cli.sent == ["a long job", "next"]
    assert cli.pane == _BUSY


@pytest.mark.parametrize(
    "content",
    ["read @notes.txt", "@notes.txt", "first line\n@notes.txt", "read @notes.txt\n", "see #12"],
)
def test_a_message_that_ends_with_a_mention_is_sent(
    bridge_dir: Path, monkeypatch: pytest.MonkeyPatch, content: str
) -> None:
    cli = _connect(monkeypatch, _IDLE)
    cli.file_list = True
    bridge.inject_user_message(bridge_dir, content=content)
    assert [text.splitlines() for text in cli.sent] == [content.splitlines()]


def test_the_automatic_answer_to_the_trust_question_stays(
    bridge_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cli = _connect(monkeypatch, _TRUST_QUESTION)
    assert bridge.wait_for_ready(bridge_dir, timeout_s=0.05) is False
    assert cli.keys == ["Enter"]


def test_a_narrow_composer_is_ready_when_it_appears_after_folder_trust(
    bridge_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cli = _connect(monkeypatch, _TRUST_QUESTION)
    narrow = _composer(
        " ← open sidebar · Interactive · Manual Approval    example-provider/long-model…"
    )
    frames = iter([_TRUST_QUESTION, _TRUST_QUESTION])
    monkeypatch.setattr(bridge, "_capture_pane", lambda _socket, _target: next(frames, narrow))

    assert bridge.wait_for_ready(bridge_dir, timeout_s=0.5, poll_interval_s=0)
    assert cli.keys == ["Enter"]


def _captures_until_settled(
    monkeypatch: pytest.MonkeyPatch, starting: list[str], then: Callable[[int], str]
) -> list[str]:
    """The captures of a start that shows *starting* and then, by its number, each of *then*."""
    captures: list[str] = []

    def capture(_socket: str, _target: str) -> str:
        step = len(captures)
        captures.append(starting[step] if step < len(starting) else then(step))
        return captures[-1]

    monkeypatch.setattr(bridge, "_POLL_INTERVAL_S", 0.001)
    monkeypatch.setattr(bridge, "_capture_pane", capture)
    bridge._settle_pane("sock", "cop:0.0", timeout_s=5)
    return captures


def test_a_message_does_not_wait_for_the_rest_of_a_starting_screen(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Around an input box that takes text, Copilot goes on drawing for about ten seconds."""
    loading = [_composer(" ◐ Loading: 2 MCP servers"), _composer(_IDLE_STATUS, chat=" Loading…")]
    captures = _captures_until_settled(
        monkeypatch, loading * 3, lambda step: _composer(_IDLE_STATUS, chat=f" tip {step}")
    )
    # Never during "Loading", and not at the first look without it.
    assert len(captures) == len(loading * 3) + bridge._SETTLE_STABLE_POLLS


@pytest.mark.parametrize("pane", ["a welcome", _composer(_IDLE_STATUS, chat=" ● Loading is slow")])
def test_another_screen_must_stand_still(monkeypatch: pytest.MonkeyPatch, pane: str) -> None:
    """Also one whose chat only speaks of loading."""
    moving = [f"{pane} {step}" for step in range(5)]
    captures = _captures_until_settled(monkeypatch, moving, lambda _step: pane)
    assert captures[len(moving) :] == [pane] * (1 + bridge._SETTLE_STABLE_POLLS)


def test_a_message_waits_for_no_still_pane_while_a_turn_is_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(bridge, "_POLL_INTERVAL_S", 0.001)
    monkeypatch.setattr(bridge, "_capture_pane", _Cli(_BUSY).capture)
    started = time.monotonic()
    bridge._settle_pane("sock", "cop:0.0", timeout_s=30)
    assert time.monotonic() - started < 1


def test_a_turn_that_opens_during_the_wait_ends_it(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bridge, "_POLL_INTERVAL_S", 0.001)
    frames = iter(f"sending {step}" for step in range(3))
    cli = _Cli(_BUSY)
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
    ("pane", "ready"),
    [(_IDLE, True), (_BUSY, True), (_DRAFT, True), (_COMMAND_QUESTION, False), ("Loading", False)],
    ids=["idle", "turn", "draft", "question", "loading"],
)
def test_a_composer_on_screen_counts_as_started(
    bridge_dir: Path, monkeypatch: pytest.MonkeyPatch, pane: str, ready: bool
) -> None:
    _connect(monkeypatch, pane)
    assert bridge.wait_for_ready(bridge_dir, timeout_s=0.05) is ready
