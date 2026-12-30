"""
A submit whose draft was never seen is confirmed from the transcript or the pane.

A tall prompt pasted into a pane of a few rows can leave no visible draft. The
Enter then goes out blind; these tests cover how delivery decides afterwards
whether the turn started, retries, or fails loudly.
"""

from __future__ import annotations

import contextlib
import json
from collections.abc import Iterator
from pathlib import Path

import pytest

from omnigent.harnesses.claude_native import bridge as claude_native_bridge
from omnigent.harnesses.claude_native import unverified_submit
from omnigent.harnesses.claude_native.submit_verification import (
    SubmitBoundary,
    capture_submit_boundary,
)
from omnigent.harnesses.claude_native.unverified_submit import has_fresh_user_prompt

_RULE = "──────────────────────────────"
_SESSION = "native-session-1"
_NEEDLE = "refactor the importer"
_EMPTY_PANE = f"{_RULE}\n❯ \n{_RULE}\n  ? for shortcuts\n"
_DRAFT_PANE = f"{_RULE}\n❯ {_NEEDLE}\n{_RULE}\n  ? for shortcuts\n"
_ECHO_PANE = f"❯ {_NEEDLE}\n\n● Working on it\n{_EMPTY_PANE}"


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def sleep(self, seconds: float) -> None:
        self.now += seconds

    def monotonic(self) -> float:
        return self.now

    def time(self) -> float:
        return self.now


def _user_record(text: object, **overrides: object) -> str:
    record = {
        "type": "user",
        "sessionId": _SESSION,
        "uuid": "u-1",
        "message": {"role": "user", "content": text},
        **overrides,
    }
    return json.dumps(record) + "\n"


@pytest.fixture
def transcript(tmp_path: Path) -> tuple[Path, SubmitBoundary]:
    path = tmp_path / "transcript.jsonl"
    path.write_text('{"type": "summary"}\n', encoding="utf-8")
    boundary = capture_submit_boundary(path, _SESSION)
    assert boundary is not None
    return path, boundary


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    fake = _Clock()
    monkeypatch.setattr(claude_native_bridge, "time", fake)
    monkeypatch.setattr(unverified_submit, "time", fake)
    return fake


def _confirm(boundary: SubmitBoundary | None, *, needle: str = _NEEDLE, echoes: int = 0) -> None:
    unverified_submit.confirm_unverified_submit(
        "/tmp/example/tmux.sock",
        "main",
        needle=needle,
        tail_needle="",
        bridge_dir=Path("/tmp/example/bridge"),
        submit_boundary=boundary,
        submitted_text=f"{needle}\nsecond line",
        echoes_before=echoes,
    )


def _panes(monkeypatch: pytest.MonkeyPatch, *panes: str) -> None:
    """Show each pane once, then the last one for every later capture."""
    queue = list(panes)
    monkeypatch.setattr(
        claude_native_bridge,
        "_capture_pane",
        lambda *_args, **_kw: queue.pop(0) if len(queue) > 1 else queue[0],
    )


@pytest.mark.parametrize(
    ("content", "overrides", "expected"),
    [
        (f"{_NEEDLE}\nand more", {}, True),
        ([{"type": "text", "text": f"{_NEEDLE} and more"}], {}, True),
        ("  refactor   the\nimporter", {}, True),
        ("something else", {}, False),
        (_NEEDLE, {"isSidechain": True}, False),
        (_NEEDLE, {"sessionId": "another-session"}, False),
        (_NEEDLE, {"type": "assistant"}, False),
    ],
    ids=[
        "string",
        "text-blocks",
        "whitespace",
        "other-text",
        "sidechain",
        "other-session",
        "role",
    ],
)
def test_has_fresh_user_prompt_reads_main_thread_user_records(
    transcript: tuple[Path, SubmitBoundary],
    content: object,
    overrides: dict[str, object],
    expected: bool,
) -> None:
    path, boundary = transcript
    with path.open("a", encoding="utf-8") as handle:
        handle.write(_user_record(content, **overrides))

    assert has_fresh_user_prompt(boundary, _NEEDLE) is expected


def test_has_fresh_user_prompt_ignores_records_before_the_boundary(tmp_path: Path) -> None:
    path = tmp_path / "transcript.jsonl"
    path.write_text(_user_record(_NEEDLE), encoding="utf-8")
    boundary = capture_submit_boundary(path, _SESSION)
    assert boundary is not None

    assert has_fresh_user_prompt(boundary, _NEEDLE) is False
    assert has_fresh_user_prompt(boundary, "") is False


def test_a_recorded_turn_confirms_delivery(
    transcript: tuple[Path, SubmitBoundary],
    clock: _Clock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path, boundary = transcript
    path.write_text(path.read_text(encoding="utf-8") + _user_record(_NEEDLE), encoding="utf-8")
    _panes(monkeypatch, _EMPTY_PANE)

    _confirm(boundary)


def test_a_new_echo_above_an_empty_composer_confirms_delivery(
    transcript: tuple[Path, SubmitBoundary],
    clock: _Clock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _panes(monkeypatch, _EMPTY_PANE, _ECHO_PANE)

    _confirm(transcript[1], echoes=0)


def test_nothing_showing_the_message_fails_instead_of_finishing(
    transcript: tuple[Path, SubmitBoundary],
    clock: _Clock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _panes(monkeypatch, _EMPTY_PANE)

    with pytest.raises(RuntimeError, match="could not be confirmed"):
        _confirm(transcript[1])

    assert clock.now >= claude_native_bridge._SUBMIT_VERIFY_TIMEOUT_S


def test_a_late_draft_gets_the_enter_retries(
    transcript: tuple[Path, SubmitBoundary],
    clock: _Clock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: list[tuple[str, ...]] = []
    monkeypatch.setattr(claude_native_bridge, "_run_tmux", lambda *args: sent.append(args))
    monkeypatch.setattr(claude_native_bridge, "has_pending_user_prompt", lambda _dir: False)
    # The draft shows after the blind Enter and clears once the retried Enter lands.
    _panes(monkeypatch, _EMPTY_PANE, *[_DRAFT_PANE] * 12, _ECHO_PANE)

    _confirm(transcript[1])

    assert [call[-1] for call in sent] == ["Enter"]


def test_a_draft_that_never_clears_raises_not_accepted(
    transcript: tuple[Path, SubmitBoundary],
    clock: _Clock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(claude_native_bridge, "_run_tmux", lambda *_args: None)
    monkeypatch.setattr(claude_native_bridge, "has_pending_user_prompt", lambda _dir: False)
    _panes(monkeypatch, _DRAFT_PANE)

    with pytest.raises(claude_native_bridge.ClaudeMessageNotAccepted):
        _confirm(transcript[1])


def test_empty_pane_without_transcript_cannot_confirm_delivery(
    clock: _Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    _panes(monkeypatch, _EMPTY_PANE)

    with pytest.raises(RuntimeError, match="could not be confirmed"):
        _confirm(None)


def test_submit_without_a_needle_stays_blind(clock: _Clock) -> None:
    _confirm(None, needle="")

    assert clock.now == 0.0


def _grow(result: bool) -> contextlib.AbstractContextManager[bool]:
    @contextlib.contextmanager
    def fake(_socket: str, _target: str) -> Iterator[bool]:
        yield result

    return fake("", "")


@pytest.mark.parametrize(
    ("grew", "panes", "expected", "last_pane"),
    [
        (True, [_EMPTY_PANE, _DRAFT_PANE], True, _DRAFT_PANE),
        (True, [_EMPTY_PANE], False, _EMPTY_PANE),
        (False, [_DRAFT_PANE], False, ""),
    ],
    ids=["draft-appears-after-growing", "still-hidden", "pane-cannot-grow"],
)
def test_recheck_looks_for_the_draft_only_after_growing_the_pane(
    clock: _Clock,
    monkeypatch: pytest.MonkeyPatch,
    grew: bool,
    panes: list[str],
    expected: bool,
    last_pane: str,
) -> None:
    monkeypatch.setattr(
        claude_native_bridge, "_usable_composer_height", lambda *_args: _grow(grew)
    )
    _panes(monkeypatch, *panes)

    seen, pane = unverified_submit.recheck_draft_in_tall_pane(
        "/tmp/example/tmux.sock",
        "main",
        needle=_NEEDLE,
        tail_needle="",
        fallback_pane="",
    )

    assert seen is expected
    assert pane == last_pane


def test_recheck_leaves_a_pane_of_24_rows_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    tall_pane = "\n" * 23 + _EMPTY_PANE

    def refuse(*_args: object) -> contextlib.AbstractContextManager[bool]:
        raise AssertionError("a 24-row pane was resized")

    monkeypatch.setattr(claude_native_bridge, "_usable_composer_height", refuse)

    seen, pane = unverified_submit.recheck_draft_in_tall_pane(
        "/tmp/example/tmux.sock",
        "main",
        needle=_NEEDLE,
        tail_needle="",
        fallback_pane=tall_pane,
    )

    assert (seen, pane) == (False, tall_pane)
