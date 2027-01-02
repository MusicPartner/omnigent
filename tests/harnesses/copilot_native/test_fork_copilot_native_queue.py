"""A message sent during a turn reaches that turn, and answers no question on its way.

The screens are those of Copilot CLI 1.0.129.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from omnigent._fork import copilot_native_open_calls as open_calls
from omnigent._fork import copilot_native_queue as queue
from omnigent._fork.copilot_native_pane import _shows_the_queue, _typed
from omnigent._fork.copilot_native_turns import _Launch, _write_launch, watch_prompt_receipt

_QUEUED = """\
 ◉ Searched *.0 in .
Queued ({count}) ctrl+q to manage
 └ go on
 ~/work
╻▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄
┃ {draft}
╹▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀
 ◉ Working · 22 B ctrl+c interrupt
"""
_LIST = """\
╭───────────────────────────────────────────╮
│ Queued messages                           │
│ ───────────────────────────────────────── │
│ {items}                             │
│                                           │
│ ↑/↓ move · space grab · enter edit · x    │
│ delete · r repeat · s send now · esc      │
│ close                                     │
╰───────────────────────────────────────────╯
"""
_LOWEST_LIST = """\
│ ▸  1  interactive  go on                         │
│                                                  │
│ ↑/↓ move · space grab · enter edit · x delete ·  │
│ r repeat · s send now · esc close                │
╰──────────────────────────────────────────────────╯
"""
_QUESTION = """\
│ │ echo "· space grab ·"                   │ │
│ Do you want to run this command?            │
│ ❯ 1. Yes                                    │
│ ↑/↓ to navigate · enter to select · esc     │
│ to cancel                                   │
╰─────────────────────────────────────────────╯
"""


class _Copilot:
    """Copilot's queue: an Escape goes to a question first, then to the list."""

    def __init__(self, *messages: str) -> None:
        self.queue = list(messages)
        self.sent: list[str] = []
        self.keys: list[str] = []
        self.draft = ""
        self.idle = False
        self.list_open = self.question = self.declined = self.low = False
        self.stray_escapes = 0
        # How many looks still show the screen from before a key.
        self.slow = self._stale = 0
        self._screen = ""
        self.typing = threading.RLock()

    def _now(self) -> str:
        if self.question:
            return _QUESTION
        if self.list_open and self.low:
            return _LOWEST_LIST
        if self.list_open:
            count = len(self.queue)
            items = (
                f"{count} item{'s' if count > 1 else ''} queued"
                if count
                else "(the queue is empty"
            )
            return _LIST.format(items=items)
        screen = _QUEUED.format(count=len(self.queue), draft=self.draft)
        return screen if self.queue else screen.replace("Queued (0) ctrl+q to manage", "")

    def look(self) -> str:
        if self._stale:
            self._stale -= 1
            return self._screen
        self._screen = self._now()
        return self._screen

    def press(self, *keys: str) -> None:
        self._stale = self.slow
        for key in keys:
            self.keys.append(key)
            if self.question:
                self.declined = self.declined or key == "Escape"
            elif self.list_open and key == "s" and self.queue:
                # A command is only marked to run next, and stays.
                if not self.queue[0].startswith("/"):
                    self.sent.append(self.queue.pop(0))
            elif self.list_open and key == "Escape":
                self.list_open = False
            elif key == "Escape":
                self.stray_escapes += 1
            elif key == "C-q" and not self.list_open:
                assert not self.draft, "a person's draft was queued"
                self.list_open = bool(self.queue)

    def terminal(self) -> queue.Terminal:
        def watch(content: str) -> Callable[[], bool]:
            offset = len(self.sent)
            return lambda: content in self.sent[offset:]

        return queue.Terminal(
            self.look,
            self.press,
            _typed,
            _shows_the_queue,
            self.typing,
            watch,
            lambda pane: self.idle and _typed(pane) is not None,
        )


def test_only_one_message_is_promoted_before_copilot_records_it(bridge_dir: Path) -> None:
    copilot = _Copilot("one", "two", "three", "four")
    press = copilot.press
    promoted: list[str] = []

    def delayed_receipt(*keys: str) -> None:
        press(*keys)
        if "s" in keys:
            promoted[:] = [copilot.sent.pop()]

    copilot.press = delayed_receipt  # type: ignore[method-assign]
    with copilot.typing:
        for waiting in range(4):
            _send(bridge_dir, copilot, waiting)
    try:
        for message in ("one", "two", "three", "four"):
            _until(lambda: bool(promoted) and not copilot.list_open)
            _stays(lambda sent=message: promoted == [sent], 0.15)
            copilot.sent.append(promoted.pop())
        assert copilot.sent == ["one", "two", "three", "four"]
    finally:
        with copilot.typing:
            copilot.sent.extend(promoted)
            copilot.queue.clear()


def _send(bridge_dir: Path, copilot: _Copilot, waiting: int | None = None) -> None:
    """Report the last queued message, with *waiting* others before it."""
    count = len(copilot.queue) - 1 if waiting is None else waiting
    before = _QUEUED.format(count=count, draft="") if count else ""
    queue.send_into_turn(bridge_dir, copilot.terminal(), before, copilot.queue[count])


def test_only_the_promoted_prompt_counts_as_a_receipt(bridge_dir: Path) -> None:
    events = bridge_dir / "events.jsonl"
    _write_launch(bridge_dir, _Launch("", "", str(events), 0))

    def record(kind: str, content: str, **fields: str) -> None:
        with events.open("a", encoding="utf-8") as log:
            log.write(
                json.dumps(
                    {"id": str(log.tell()), "type": kind, "data": {"content": content}, **fields}
                )
                + "\n"
            )

    record("user.message", "go on")
    received = watch_prompt_receipt(bridge_dir, "go on")
    assert not received()
    record("user.message", "unrelated")
    record("user.message", "go on", agentId="child")
    record("abort", "")
    assert not received()
    record("user.message", "go on")
    assert received()


def test_a_missing_receipt_retires_the_sender_after_the_queue_drains(bridge_dir: Path) -> None:
    copilot = _Copilot("first", "second")
    press = copilot.press

    def without_receipt(*keys: str) -> None:
        press(*keys)
        if "s" in keys:
            copilot.sent.clear()

    copilot.press = without_receipt  # type: ignore[method-assign]
    with copilot.typing:
        for waiting in range(2):
            _send(bridge_dir, copilot, waiting)
    try:
        _until(lambda: copilot.queue == ["second"] and not copilot.list_open)
        _stays(lambda: copilot.queue == ["second"], 0.15)
        copilot.queue.clear()
        _stays(lambda: bridge_dir in queue._senders, 0.15)
        copilot.idle = True
        _until(lambda: bridge_dir not in queue._senders)
        copilot.press = press  # type: ignore[method-assign]
        copilot.idle = False
        copilot.queue.append("next turn")
        _send(bridge_dir, copilot)
        _until(lambda: bridge_dir not in queue._senders)
        assert copilot.sent == ["next turn"]
    finally:
        copilot.queue.clear()
        copilot.idle = True


def test_a_receipt_timeout_leaves_later_prompts_for_copilot_to_drain(
    bridge_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(queue, "_RECEIPT_WAIT_S", 0.3)
    copilot = _Copilot("first")
    press = copilot.press

    def lose_first_receipt(*keys: str) -> None:
        press(*keys)
        if copilot.sent == ["first"]:
            copilot.sent.clear()

    copilot.press = lose_first_receipt  # type: ignore[method-assign]
    _send(bridge_dir, copilot)
    try:
        _until(lambda: not copilot.queue and not copilot.list_open)
        with copilot.typing:
            copilot.queue.append("queued at timeout")
            _send(bridge_dir, copilot)
        _stays(lambda: copilot.queue == ["queued at timeout"], 0.5)
        with copilot.typing:
            copilot.queue.append("queued after timeout")
            _send(bridge_dir, copilot)
        _stays(lambda: copilot.queue == ["queued at timeout", "queued after timeout"], 0.15)
        assert copilot.keys.count("s") == 1

        copilot.queue.clear()
        copilot.idle = True
        _until(lambda: bridge_dir not in queue._senders)
        copilot.idle = False
        copilot.queue.append("next turn")
        _send(bridge_dir, copilot)
        _until(lambda: copilot.sent == ["next turn"])
    finally:
        copilot.queue.clear()
        copilot.idle = True


@pytest.fixture(autouse=True)
def fast(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(queue, "_POLL_S", 0.002)
    monkeypatch.setattr(queue, "_LOOK_S", 0.01)
    monkeypatch.setattr(queue, "_GONE_S", 0.1)
    monkeypatch.setattr(open_calls, "_POLL_S", 0.002)
    yield
    _until(lambda: not queue._senders)


def _until(done: Callable[[], bool], timeout_s: float = 10.0) -> None:
    end = time.monotonic() + timeout_s
    while not done():
        assert time.monotonic() < end, "nothing happened"
        time.sleep(0.005)


def _stays(condition: Callable[[], bool], seconds: float) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        assert condition()
        time.sleep(0.005)


def _lets_a_message_in(bridge_dir: Path, soon: bool) -> None:
    if soon:
        _until(lambda: open_calls.no_question_can_come(bridge_dir, 60.0))
    else:
        _stays(lambda: not open_calls.no_question_can_come(bridge_dir, 60.0), 0.15)


def _hook(bridge_dir: Path, event: str, tool: str, call_id: str = "", **answer: str) -> None:
    body = {"toolName": tool, **({"toolCallId": call_id} if call_id else {})}
    with open_calls.answering(bridge_dir, event, body, answer):
        pass


@pytest.fixture
def bridge_dir(tmp_path: Path) -> Path:
    queue.queue_env(tmp_path, {})
    return tmp_path


# Recorded with 6 waiting messages at 10 rows; the line with their number is off the screen.
_LOW_ENTRIES = """  Current   Sessions   Issues   Pull requests   Gists
 └ waiting 1
 └ waiting 2
 └ 2 More Items...
 └ waiting 5
 └ waiting 6
 ~/work
╻▄▄▄▄▄▄▄▄▄▄▄▄
┃
"""


@pytest.mark.parametrize(
    ("screen", "waiting", "is_list"),
    [
        (_QUEUED.format(count=1, draft=""), 1, False),
        (" a session │ ◉ Searched\n           │Queued (12) ctrl+q to manage\n", 12, False),
        (" ● Queued (1) without the list\n", 0, False),
        (_LOW_ENTRIES, 6, False),
        # A result in the chat looks like an entry, but stands elsewhere.
        (_LOW_ENTRIES.replace(" ~/work\n", " ● Done\n\n ~/work\n"), 0, False),
        (f"{_LOW_ENTRIES}╹▀▀▀▀\n ◉ Working · 22 B\n", 0, False),
        (_LIST.format(items="1 item queued"), 0, True),
        (_LOWEST_LIST, 0, True),
        (_QUESTION, 0, False),
    ],
    ids=[
        "queued",
        "sidebar",
        "no-list",
        "low",
        "low-chat",
        "status",
        "list",
        "lowest",
        "question-quotes-the-list",
    ],
)
def test_the_queue_is_read(screen: str, waiting: int, is_list: bool) -> None:
    assert queue.queued_messages(screen) == waiting
    assert _shows_the_queue(screen) == is_list


@pytest.mark.parametrize("slow", [0, 20])
def test_a_message_goes_into_the_turn_between_two_calls(bridge_dir: Path, slow: int) -> None:
    copilot = _Copilot("go on")
    copilot.slow = slow
    _send(bridge_dir, copilot)
    _until(lambda: not queue._senders)
    assert copilot.sent == ["go on"]
    # A second Escape at the composer would end the turn.
    assert (copilot.list_open, copilot.stray_escapes) == (False, 0)
    assert "Enter" not in copilot.keys
    assert not (bridge_dir / open_calls.LIST_IS_OPEN).exists()


@pytest.mark.parametrize("low", [False, True])
def test_several_messages_keep_their_order(bridge_dir: Path, low: bool) -> None:
    copilot = _Copilot("one", "two", "three")
    copilot.low = low
    with copilot.typing:
        for waiting in range(3):
            _send(bridge_dir, copilot, waiting)
    _until(lambda: not queue._senders)
    assert copilot.sent == ["one", "two", "three"]
    assert not copilot.list_open


def test_a_message_waits_for_the_question_behind_a_long_command(
    bridge_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(open_calls, "_DRAWN_S", 1.0)
    copilot = _Copilot("go on")
    # One answer of the model holds two commands: all their hooks come first.
    for call_id in ("1", "2"):
        _hook(bridge_dir, "preToolUse", "powershell", call_id)
        _hook(bridge_dir, "permissionRequest", "powershell")
    _send(bridge_dir, copilot)
    _stays(lambda: copilot.keys == [], 1.3)
    _hook(bridge_dir, "postToolUse", "powershell", "1")
    _stays(lambda: copilot.keys == [], 0.1)
    copilot.question = True
    _stays(lambda: copilot.keys == [], 1.3)
    copilot.question = False
    # The second command runs now, and nothing more can be asked.
    _until(lambda: copilot.sent == ["go on"])
    assert not copilot.declined


@pytest.mark.parametrize(
    ("tool", "events", "safe"),
    [
        ("powershell", ["preToolUse", "permissionRequest"], True),
        ("bash", ["preToolUse", "permissionRequest"], True),
        # The request for permission, and so the question, may still come.
        ("powershell", ["preToolUse"], False),
        ("ask_user", ["preToolUse"], False),
        # Its server can ask something itself, and no hook tells.
        ("probe-run_it", ["preToolUse", "permissionRequest"], False),
        ("task", ["preToolUse", "permissionRequest"], False),
    ],
)
def test_only_a_command_that_runs_lets_a_message_in(
    bridge_dir: Path, monkeypatch: pytest.MonkeyPatch, tool: str, events: list[str], safe: bool
) -> None:
    monkeypatch.setattr(open_calls, "_DRAWN_S", 30.0)
    for event in events:
        _hook(bridge_dir, event, tool, "1" if event == "preToolUse" else "")
    # Its question may not be drawn yet, or it has just been answered.
    assert not open_calls.no_question_can_come(bridge_dir, 60.0)
    monkeypatch.setattr(open_calls, "_DRAWN_S", 0.0)
    _lets_a_message_in(bridge_dir, safe)
    assert not open_calls.no_question_can_come(bridge_dir, 0.0)


@pytest.mark.parametrize(("modes", "safe"), [(["auto"], False), (["auto", "off"], True)])
def test_a_command_that_a_model_judges_lets_no_message_in(
    bridge_dir: Path, monkeypatch: pytest.MonkeyPatch, modes: list[str], safe: bool
) -> None:
    monkeypatch.setattr(open_calls, "_DRAWN_S", 0.0)
    events = bridge_dir / "events.jsonl"
    _write_launch(bridge_dir, _Launch("", "", str(events), 0))
    changes = [
        {
            "id": mode,
            "type": "session.permissions_changed",
            "data": {"allowAllPermissionMode": mode},
        }
        for mode in modes
    ]
    events.write_text("".join(json.dumps(change) + "\n" for change in changes), encoding="utf-8")
    _hook(bridge_dir, "preToolUse", "powershell", "1")
    _hook(bridge_dir, "permissionRequest", "powershell")
    _lets_a_message_in(bridge_dir, safe)
    _hook(bridge_dir, "postToolUse", "powershell", "1")
    assert open_calls.no_question_can_come(bridge_dir, 60.0)


@pytest.mark.parametrize("content", [None, "", "[]", '{"1": 5}'])
def test_unknown_calls_leave_the_message_in_the_queue(tmp_path: Path, content: str | None) -> None:
    if content is not None:
        (tmp_path / "open-calls.json").write_text(content, encoding="utf-8")
    _hook(tmp_path, "postToolUse", "powershell", "1")
    copilot = _Copilot("go on")
    _send(tmp_path, copilot)
    _stays(lambda: copilot.keys == [], 0.15)
    # The end of the turn, or a Stop, empties the queue.
    copilot.queue.clear()
    _until(lambda: not queue._senders)


@pytest.mark.parametrize(
    ("queued", "draft"), [(["go on"], "half a sentence"), (["the person's own", "go on"], "")]
)
def test_what_a_person_typed_stays(bridge_dir: Path, queued: list[str], draft: str) -> None:
    copilot = _Copilot(*queued)
    copilot.draft = draft
    _send(bridge_dir, copilot)
    _stays(lambda: not copilot.keys and not copilot.sent, 0.15)
    copilot.queue.clear()


@pytest.mark.parametrize("own", ["the person's own", "/rename abc"])
def test_what_is_queued_behind_a_message_is_not_sent_with_it(bridge_dir: Path, own: str) -> None:
    copilot = _Copilot("go on", own, "and then")
    with copilot.typing:
        _send(bridge_dir, copilot, 0)
        _send(bridge_dir, copilot)
    _until(lambda: copilot.sent == ["go on"] and not copilot.list_open)
    _stays(lambda: copilot.queue == [own, "and then"] and not copilot.list_open, 0.2)
    # The turn ends, and Copilot sends the next one by itself.
    copilot.queue.pop(0)
    _until(lambda: not queue._senders)
    assert (copilot.sent, copilot.queue) == (["go on", "and then"], [])


def test_messages_that_copilot_sent_by_itself_are_not_counted(bridge_dir: Path) -> None:
    copilot = _Copilot("one", "two")
    copilot.draft = "keeps the list closed"
    _send(bridge_dir, copilot, 0)
    _send(bridge_dir, copilot, 1)
    sender = queue._senders[bridge_dir]
    copilot.queue.pop(0)
    _until(lambda: sender.ours == ["two"])
    copilot.queue.append("the person's own")
    copilot.draft = ""
    _until(lambda: not queue._senders)
    assert (copilot.sent, copilot.queue) == (["two"], ["the person's own"])


@pytest.mark.parametrize("behind", [[], ["go on"]], ids=["alone", "with-another"])
def test_a_list_that_sends_nothing_is_closed(
    bridge_dir: Path, monkeypatch: pytest.MonkeyPatch, behind: list[str]
) -> None:
    monkeypatch.setattr(queue, "_SCREEN_S", 0.05)
    # It took the place of a message between two looks.
    copilot = _Copilot("/rename abc", *behind)
    with copilot.typing:
        for waiting in range(len(copilot.queue)):
            _send(bridge_dir, copilot, waiting)
    _until(lambda: not queue._senders)
    assert (copilot.sent, copilot.list_open, copilot.stray_escapes) == ([], False, 0)
    assert copilot.keys.count("s") <= queue._TRIES
    # Not again: the list pauses the queue, and the message goes out when the turn ends.
    assert copilot.keys.count("C-q") == 1
    assert copilot.typing.acquire(timeout=1)
    copilot.typing.release()


def test_a_list_that_a_person_closes_keeps_nothing_waiting(bridge_dir: Path) -> None:
    copilot = _Copilot("one", "two")
    press = copilot.press

    def close(*keys: str) -> None:
        press(*keys)
        copilot.list_open = copilot.list_open and "s" not in keys

    copilot.press = close  # type: ignore[method-assign]
    with copilot.typing:
        for waiting in range(2):
            _send(bridge_dir, copilot, waiting)
    _until(lambda: not queue._senders)
    assert (copilot.sent, copilot.queue, copilot.stray_escapes) == (["one", "two"], [], 0)


def test_a_list_that_no_key_closes_holds_nothing_for_ever(
    bridge_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(queue, "_SCREEN_S", 0.01)
    copilot = _Copilot("go on")
    press = copilot.press

    def ignore(*keys: str) -> None:
        if not copilot.list_open:
            press(*keys)

    copilot.press = ignore  # type: ignore[method-assign]
    _send(bridge_dir, copilot)
    _until(lambda: copilot.list_open)
    _until(lambda: not (bridge_dir / open_calls.LIST_IS_OPEN).exists())
    copilot.list_open = False
    copilot.queue.clear()


def test_a_question_over_the_list_gets_no_escape(bridge_dir: Path) -> None:
    copilot = _Copilot("go on")
    press = copilot.press

    def ask_first(*keys: str) -> None:
        press(*keys)
        if keys == ("C-q",):
            copilot.question = True
            threading.Timer(0.1, setattr, (copilot, "question", False)).start()

    copilot.press = ask_first  # type: ignore[method-assign]
    _send(bridge_dir, copilot)
    _until(lambda: not queue._senders)
    assert (copilot.sent, copilot.declined, copilot.list_open) == (["go on"], False, False)


def test_a_failed_look_does_not_leave_the_list_open(bridge_dir: Path) -> None:
    copilot = _Copilot("go on")
    look, failed = copilot.look, 0

    def sometimes() -> str:
        nonlocal failed
        failed += copilot.list_open
        return "" if copilot.list_open and failed < 5 else look()

    copilot.look = sometimes  # type: ignore[method-assign]
    _send(bridge_dir, copilot)
    _until(lambda: not queue._senders)
    assert (copilot.sent, copilot.list_open) == (["go on"], False)


def _answer_time(
    bridge_dir: Path, event: str, call_id: str
) -> tuple[threading.Thread, list[float]]:
    answered: list[float] = []

    def answer() -> None:
        _hook(bridge_dir, event, "powershell", call_id)
        answered.append(time.monotonic())

    thread = threading.Thread(target=answer)
    thread.start()
    return thread, answered


def test_a_decision_is_held_while_the_list_is_open(bridge_dir: Path) -> None:
    with open_calls.announced(bridge_dir, open_calls.LIST_IS_OPEN):
        assert open_calls.no_question_can_come(bridge_dir, 0.0)
        thread, answered = _answer_time(bridge_dir, "preToolUse", "1")
        # The sender sees the call although its hook has not been answered.
        _until(lambda: not open_calls.no_question_can_come(bridge_dir, 60.0))
        _stays(lambda: not answered, 0.1)
    thread.join(5)
    assert len(answered) == 1


@pytest.mark.parametrize("limit", ["_RENEWED_S", "_LONGEST_HOLD_S"])
def test_a_dead_or_stuck_sender_holds_nothing_for_long(
    bridge_dir: Path, monkeypatch: pytest.MonkeyPatch, limit: str
) -> None:
    monkeypatch.setattr(open_calls, limit, 0.2)
    with open_calls.announced(bridge_dir, open_calls.LIST_IS_OPEN) as renew:
        thread, answered = _answer_time(bridge_dir, "preToolUse", "1")
        end = time.monotonic() + 5
        while not answered and time.monotonic() < end:
            if limit == "_LONGEST_HOLD_S":
                renew()
            time.sleep(0.01)
        assert answered
    thread.join(5)


def test_the_end_of_the_last_call_waits_for_a_message(bridge_dir: Path) -> None:
    for call_id in ("1", "2"):
        _hook(bridge_dir, "preToolUse", "powershell", call_id)
    with open_calls.announced(bridge_dir, open_calls.MESSAGE_WAITS):
        # Behind the first call no message can go in, so its end is not held.
        first, answered = _answer_time(bridge_dir, "postToolUse", "1")
        first.join(2)
        assert answered
        last, answered = _answer_time(bridge_dir, "postToolUse", "2")
        _until(lambda: open_calls.no_question_can_come(bridge_dir, 0.0))
        _stays(lambda: not answered, 0.05)
    last.join(5)
    assert answered


def test_a_message_that_cannot_go_in_does_not_hold_the_model_for_long(
    bridge_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(open_calls, "_BETWEEN_CALLS_S", 0.1)
    _hook(bridge_dir, "preToolUse", "powershell", "1")
    with open_calls.announced(bridge_dir, open_calls.MESSAGE_WAITS):
        thread, answered = _answer_time(bridge_dir, "postToolUse", "1")
        thread.join(2)
        assert answered


@pytest.mark.parametrize(
    ("event", "answer"),
    [
        ("preToolUse", {"permissionDecision": "deny"}),
        ("permissionRequest", {"behavior": "deny"}),
    ],
)
def test_a_refused_call_is_not_open(bridge_dir: Path, event: str, answer: dict[str, str]) -> None:
    if event == "permissionRequest":
        _hook(bridge_dir, "preToolUse", "create", "1")
    _hook(bridge_dir, event, "create", "1" if event == "preToolUse" else "", **answer)
    assert open_calls.no_question_can_come(bridge_dir, 0.0)


@pytest.mark.parametrize("ending", ["declined", "stopped", "stopped before"])
def test_copilots_recording_ends_a_call_without_a_hook(bridge_dir: Path, ending: str) -> None:
    events = bridge_dir / "events.jsonl"
    _write_launch(bridge_dir, _Launch("", "", str(events), 0))
    _hook(bridge_dir, "preToolUse", "create", "1")
    assert not open_calls.no_question_can_come(bridge_dir, 60.0)
    record = {"id": "a", "timestamp": "2099-01-01T00:00:00.000Z", "type": "abort", "data": {}}
    if ending == "declined":
        record |= {"type": "tool.execution_complete", "data": {"toolCallId": "1"}}
    if ending == "stopped before":
        record |= {"timestamp": "2020-01-01T00:00:00.000Z"}
    events.write_text(json.dumps(record) + "\n", encoding="utf-8")
    assert open_calls.no_question_can_come(bridge_dir, 60.0) == (ending != "stopped before")


def test_the_persons_switches_stay(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    name = "COPILOT_CLI_ENABLED_FEATURE_FLAGS"
    monkeypatch.delenv(name, raising=False)
    assert queue.queue_env(tmp_path, {}) == {name: "QUEUE_MANAGER"}
    assert queue.queue_env(tmp_path, {name: "A,B"}) == {name: "A,B,QUEUE_MANAGER"}
    monkeypatch.setenv(name, "C")
    assert queue.queue_env(tmp_path, {}) == {name: "C,QUEUE_MANAGER"}
