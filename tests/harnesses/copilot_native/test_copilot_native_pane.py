"""Stop, message delivery and readiness of the native Copilot terminal on every platform.

The screens are those of Copilot CLI 1.0.129, with shorter lines.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from pathlib import Path

import pytest

from omnigent._fork import copilot_native_pane
from omnigent.harnesses.copilot_native import bridge

_BLOCK_EDGE = "╹" + "▀" * 60
_RULE = "─" * 60
_IDLE_STATUS = (
    " ← open sidebar · Interactive · Manual Approval · / commands · ? help        gpt-4.1"
)
_DRAFT_STATUS = " Interactive · Manual Approval · @ files/sessions · # issues        gpt-4.1"
_BUSY_STATUS = " ● Working · 111 B                    ctrl+c interrupt"
_EXIT_STATUS = " ctrl+c again to exit"
_SHELL_STATUS = (
    " ← open sidebar · Shell · Manual Approval · / commands · esc exit shell mode   gpt-4.1"
)
_SHELL_DRAFT_STATUS = (
    " Shell · Manual Approval                                               gpt-4.1"
)


def _composer(
    status: str, *, chat: str = " ● done", draft: str = "", edge: str = _BLOCK_EDGE
) -> str:
    return f"{chat}\n{_RULE}\n❯ {draft}\n{edge}\n{status}\n"


_IDLE = _composer(_IDLE_STATUS)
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
# A full-screen picker: a rule above its key hints, but no composer.
_PICKER = (
    f" Select a model\n ❯ gpt-4.1\n{_RULE}\n ↑/↓ to navigate · enter to select · esc to cancel"
)


class _Cli:
    """A CLI whose Ctrl+C stops a turn, arms the exit when idle, and then quits.

    Enter in a question approves its command, as in the real one.
    """

    def __init__(self, pane: str) -> None:
        self.pane = pane
        self.keys: list[str] = []
        self.approved = False
        self.quit = False
        self.draft = ""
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
            if "❯ 1. Yes" not in self.pane:
                self.draft = self._buffer
                self.pane = _composer(_DRAFT_STATUS, draft=self.draft)
            self.on_paste()
        elif command == "send-keys":
            self.press(key)
        return subprocess.CompletedProcess(argv, 0, stdout, "")

    def press(self, key: str) -> None:
        self.on_key(key)
        self.keys.append(key)
        if self.frozen:
            return
        if key == "Enter":
            if "❯ 1. Yes" in self.pane:
                self.approved = True
            elif self.file_list and self.draft.split()[-1][0] in "@#" and self.draft[-1] != " ":
                self.file_list = False
            elif self.draft:
                self.sent.append(self.draft.rstrip())
                self.draft = ""
                self.pane = _IDLE
                self.captures_until_open = 3
        elif key == "C-c":
            self.quit = self.quit or self.pane == _EXIT_ARMED
            stops = self.pane == _BUSY or "❯ 1. Yes" in self.pane
            self.pane = _IDLE if stops else _EXIT_ARMED


@pytest.fixture
def bridge_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(bridge, "_BRIDGE_ROOT", tmp_path / "root")
    monkeypatch.setattr(bridge, "_POLL_INTERVAL_S", 0.001)
    monkeypatch.setattr(bridge, "_PASTE_SETTLE_S", 0)
    monkeypatch.setattr(bridge, "_PASTE_COMMIT_TIMEOUT_S", 0.05)
    monkeypatch.setattr(copilot_native_pane, "_TURN_OPENS_S", 0.5)
    folder = tmp_path / "root" / "session"
    bridge.prepare_bridge_files(folder)
    bridge.write_tmux_target(folder, socket_path=Path("sock"), tmux_target="cop:0.0")
    return folder


def _connect(monkeypatch: pytest.MonkeyPatch, pane: str) -> _Cli:
    import subprocess

    cli = _Cli(pane)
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
    [_IDLE, _DRAFT, _BUSY, _EXIT_ARMED, _composer(_IDLE_STATUS, edge=_RULE)],
    ids=["idle", "draft", "turn", "exit-armed", "plain-edge"],
)
@pytest.mark.parametrize(
    "content", ["please go on", "\n".join(["line"] * 14)], ids=["short", "long"]
)
def test_a_message_reaches_the_composer(
    bridge_dir: Path, monkeypatch: pytest.MonkeyPatch, pane: str, content: str
) -> None:
    cli = _connect(monkeypatch, pane)
    bridge.inject_user_message(bridge_dir, content=content)
    assert [text.splitlines() for text in cli.sent] == [content.splitlines()]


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


class _ShellMode:
    """The CLI's shell mode: Backspace leaves it, but only from an empty composer."""

    def __init__(
        self, cli: _Cli, draft: list[str], *, name: str = "Shell", stuck: bool = False
    ) -> None:
        self.cli, self.draft, self.name, self.stuck = cli, draft, name, stuck
        self.ran = False
        cli.on_key, cli.on_paste = self.press, self.paste
        self.show()

    def show(self) -> None:
        status = _SHELL_DRAFT_STATUS if self.draft else _SHELL_STATUS
        status = status.replace("Shell", self.name)
        self.cli.pane = _composer(status, draft="\n".join(self.draft))

    def press(self, key: str) -> None:
        if key != "BSpace" or self.stuck:
            return
        if self.draft:
            self.draft.pop()
            self.show()
        else:
            self.cli.pane = _IDLE

    def paste(self) -> None:
        self.ran = self.ran or self.cli.keys[-1] != "BSpace"


@pytest.mark.parametrize("draft", [[], ["dir"], ["one", "two"]], ids=["empty", "line", "lines"])
@pytest.mark.parametrize("behind_a_question", [False, True])
@pytest.mark.parametrize("name", ["Shell", "shell"], ids=["newer-cli", "older-cli"])
def test_a_message_leaves_the_shell_mode_a_person_opened(
    bridge_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    draft: list[str],
    behind_a_question: bool,
    name: str,
) -> None:
    cli = _connect(monkeypatch, _COMMAND_QUESTION)
    shell = _ShellMode(cli, list(draft), name=name)
    if behind_a_question:
        cli.pane = _COMMAND_QUESTION
        answer = threading.Timer(0.3, shell.show)
        answer.start()
    bridge.inject_user_message(bridge_dir, content="please go on", timeout_s=0.05)
    assert cli.sent == ["please go on"]
    assert not shell.ran
    assert cli.keys.count("BSpace") == len(draft) + 1


def test_a_message_is_not_typed_into_a_shell_mode_that_stays(
    bridge_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(bridge, "_TMUX_READY_TIMEOUT_S", 0.05)
    cli = _connect(monkeypatch, _IDLE)
    _ShellMode(cli, [], stuck=True)
    with pytest.raises(RuntimeError, match="is in shell mode"):
        bridge.inject_user_message(bridge_dir, content="echo ran", timeout_s=0.05)
    assert cli.sent == []
    assert "Enter" not in cli.keys


@pytest.mark.parametrize("content", ["echo ran", "echo ran\necho again"], ids=["line", "lines"])
def test_a_message_pasted_into_a_new_shell_mode_is_taken_back(
    bridge_dir: Path, monkeypatch: pytest.MonkeyPatch, content: str
) -> None:
    cli = _connect(monkeypatch, _IDLE)
    shells: list[_ShellMode] = []
    cli.on_paste = lambda: shells.append(_ShellMode(cli, content.splitlines()))
    with pytest.raises(RuntimeError, match="shell mode was opened"):
        bridge.inject_user_message(bridge_dir, content=content)
    assert "Enter" not in cli.keys
    assert shells[0].draft == []
    assert cli.pane == _IDLE
    bridge.inject_user_message(bridge_dir, content="please go on")
    assert cli.sent == ["please go on"]


def test_a_normal_draft_is_cleared_without_a_backspace(
    bridge_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A chat line and a draft that name the shell are no shell mode.
    chat = " $ Shell dir\n ● Interactive · Shell · done"
    cli = _connect(monkeypatch, _composer(_DRAFT_STATUS, chat=chat, draft="Shell"))
    bridge.inject_user_message(bridge_dir, content="please go on")
    assert cli.keys == ["C-a", "C-k", "Enter"]


@pytest.mark.parametrize(
    "question",
    [_COMMAND_QUESTION, _HOOK_QUESTION, _ASK_USER_FORM, _TRUST_QUESTION, _PICKER, "Loading"],
    ids=["command", "hook", "ask-user", "trust", "picker", "no-composer-yet"],
)
def test_a_message_never_answers_a_question(
    bridge_dir: Path, monkeypatch: pytest.MonkeyPatch, question: str
) -> None:
    monkeypatch.setattr(bridge, "_TMUX_READY_TIMEOUT_S", 0.05)
    cli = _connect(monkeypatch, question)
    with pytest.raises(RuntimeError, match="Copilot waits for an answer in its terminal"):
        bridge.inject_user_message(bridge_dir, content="please do NOT run it", timeout_s=0.05)
    assert cli.keys == []
    assert not cli.approved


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


@pytest.mark.parametrize(
    ("content", "kept", "error"),
    [
        ("please go on", True, None),
        ("please go on", False, "asked a question while it was typed"),
        ("\n".join(["line"] * 14), True, "asked a question while it was typed"),
        ("please go on", None, "Copilot waits for an answer in its terminal"),
    ],
    ids=["draft-kept", "paste-lost", "long-paste-unknown", "never-answered"],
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
        assert "Enter" not in cli.keys
    assert not cli.approved


def _stop(bridge_dir: Path) -> None:
    """Click Stop as the runner does: from another thread than the one that types."""
    click = threading.Thread(target=bridge.inject_interrupt, args=(bridge_dir,))
    click.start()
    click.join()


@pytest.mark.parametrize("pane", [_IDLE, _BUSY], ids=["idle", "during-a-turn"])
@pytest.mark.parametrize("clicks", [1, 5])
@pytest.mark.parametrize("key", ["C-a", "C-k", "paste", "Enter"])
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

    monkeypatch.setattr(bridge, "_capture_pane", _Cli(_BUSY).capture)
    started = time.monotonic()
    bridge._settle_pane("sock", "cop:0.0", timeout_s=30)
    assert time.monotonic() - started < 1


def test_a_turn_that_opens_during_the_wait_ends_it(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(copilot_native_pane, "_SETTLE_SLICE_S", 0.05)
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
