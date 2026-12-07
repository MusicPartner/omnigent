"""Transcript evidence that a Claude native turn is still open (W-203)."""

from __future__ import annotations

import json
import os
from pathlib import Path

from omnigent._fork.claude_native_turn_end import (
    MAX_HOLD_SECONDS,
    SETTLE_SECONDS,
    TurnState,
    should_hold_idle,
    transcript_turn_state,
)


def _assistant(*blocks: dict[str, object], stop_reason: str | None = None) -> dict[str, object]:
    return {"type": "assistant", "message": {"content": list(blocks), "stop_reason": stop_reason}}


def _user(*blocks: dict[str, object]) -> dict[str, object]:
    return {"type": "user", "message": {"content": list(blocks)}}


_PROMPT = _user({"type": "text", "text": "do the work"})
_TOOL_CALL = _assistant({"type": "tool_use", "id": "t1", "name": "Bash", "input": {}})
_TOOL_RESULT = _user({"type": "tool_result", "tool_use_id": "t1", "content": "ok"})
_TEXT = _assistant({"type": "text", "text": "Now the next step."})
_FINAL = _assistant({"type": "text", "text": "All done."}, stop_reason="end_turn")


def _write(path: Path, records: list[object]) -> Path:
    path.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")
    return path


def _states(tmp_path: Path, records: list[object]) -> list[TurnState]:
    """State after each prefix of *records*, as the forwarder would see it live."""
    return [
        transcript_turn_state(_write(tmp_path / "t.jsonl", records[: i + 1]))
        for i in range(len(records))
    ]


def test_tool_call_text_tool_call_end_of_turn(tmp_path: Path) -> None:
    records = [_PROMPT, _TOOL_CALL, _TOOL_RESULT, _TEXT, _TOOL_CALL, _TOOL_RESULT, _FINAL]
    assert _states(tmp_path, records) == [
        TurnState.OPEN,  # prompt
        TurnState.OPEN,  # tool call pending
        TurnState.OPEN,  # tool result, model has not answered
        TurnState.SETTLING,  # text with no end marker yet: more may follow
        TurnState.OPEN,
        TurnState.OPEN,
        TurnState.ENDED,
    ]


def test_assistant_text_that_ends_the_turn(tmp_path: Path) -> None:
    path = _write(tmp_path / "t.jsonl", [_PROMPT, _FINAL])
    assert transcript_turn_state(path) is TurnState.ENDED
    assert should_hold_idle(path) is False


def test_unmarked_text_holds_only_until_it_settles(tmp_path: Path) -> None:
    path = _write(tmp_path / "t.jsonl", [_PROMPT, _TEXT])
    written = path.stat().st_mtime
    assert should_hold_idle(path, now=written + 0.5) is True
    assert should_hold_idle(path, now=written + SETTLE_SECONDS + 0.5) is False


def test_pending_tool_holds_idle(tmp_path: Path) -> None:
    path = _write(tmp_path / "t.jsonl", [_PROMPT, _TOOL_CALL])
    assert should_hold_idle(path, now=path.stat().st_mtime + 600) is True
    assert MAX_HOLD_SECONDS > SETTLE_SECONDS


def test_user_interrupt_ends_the_turn(tmp_path: Path) -> None:
    interrupt = _user({"type": "text", "text": "[Request interrupted by user]"})
    path = _write(tmp_path / "t.jsonl", [_PROMPT, _TOOL_CALL, interrupt])
    assert transcript_turn_state(path) is TurnState.ENDED


def test_sidechain_and_bookkeeping_records_are_ignored(tmp_path: Path) -> None:
    records = [
        _PROMPT,
        _FINAL,
        {**_TOOL_CALL, "isSidechain": True},
        {"type": "system", "subtype": "turn_duration"},
        {"type": "file-history-snapshot"},
    ]
    assert transcript_turn_state(_write(tmp_path / "t.jsonl", records)) is TurnState.ENDED


def test_partial_trailing_record_is_skipped(tmp_path: Path) -> None:
    path = _write(tmp_path / "t.jsonl", [_PROMPT, _FINAL])
    with path.open("a", encoding="utf-8") as handle:
        handle.write('{"type": "assistant", "message": {"conte')
    assert transcript_turn_state(path) is TurnState.ENDED


def test_record_larger_than_the_tail_window(tmp_path: Path) -> None:
    big = _assistant({"type": "text", "text": "x" * 200_000}, stop_reason="end_turn")
    assert transcript_turn_state(_write(tmp_path / "t.jsonl", [_PROMPT, big])) is TurnState.ENDED


def test_missing_or_empty_transcript_never_holds(tmp_path: Path) -> None:
    assert should_hold_idle(None) is False
    assert should_hold_idle(tmp_path / "absent.jsonl") is False
    empty = tmp_path / "empty.jsonl"
    empty.write_text("", encoding="utf-8")
    assert transcript_turn_state(empty) is TurnState.UNKNOWN
    assert should_hold_idle(empty) is False
    os.remove(empty)
