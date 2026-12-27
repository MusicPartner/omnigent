"""Transcript evidence that a Claude native turn is still open (W-203)."""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import pytest

from omnigent._fork.claude_native_turn_end import (
    ACCEPTED_PENDING_SECONDS,
    MAX_HOLD_SECONDS,
    SETTLE_SECONDS,
    SUBMIT_PENDING_SECONDS,
    TurnState,
    clear_prompt_submitted,
    note_prompt_submitted,
    prompt_submit_pending,
    should_hold_idle,
    transcript_turn_state,
    wrap_paste_and_submit,
)
from omnigent.harnesses.claude_native.program_status import ClaudeProgramStatusPoller
from omnigent.harnesses.claude_native.status_file import SessionStatusPoller
from omnigent.terminals.program_status import ProgramStatusReader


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


def test_a_compaction_summary_is_not_an_open_prompt(tmp_path: Path) -> None:
    summary = _user({"type": "text", "text": "This session is being continued"})
    path = _write(tmp_path / "t.jsonl", [_PROMPT, _FINAL, {**summary, "isCompactSummary": True}])
    written = path.stat().st_mtime
    assert should_hold_idle(path, now=written + SETTLE_SECONDS - 1) is True
    assert should_hold_idle(path, now=written + SETTLE_SECONDS + 1) is False


def test_pending_tool_holds_idle(tmp_path: Path) -> None:
    path = _write(tmp_path / "t.jsonl", [_PROMPT, _TOOL_CALL])
    assert should_hold_idle(path, now=path.stat().st_mtime + 600) is True
    assert MAX_HOLD_SECONDS > SETTLE_SECONDS


def test_user_interrupt_ends_the_turn(tmp_path: Path) -> None:
    interrupt = _user({"type": "text", "text": "[Request interrupted by user]"})
    path = _write(tmp_path / "t.jsonl", [_PROMPT, _TOOL_CALL, interrupt])
    assert transcript_turn_state(path) is TurnState.ENDED


def _typed(content: str, **fields: object) -> dict[str, object]:
    return {"type": "user", "message": {"role": "user", "content": content}, **fields}


_CAVEAT = _typed("<local-command-caveat>Caveat: ...</local-command-caveat>", isMeta=True)
_MCP = _typed("<command-name>/mcp</command-name>\n<command-args>reconnect docs</command-args>")
_MCP_OUTPUT = _typed("<local-command-stdout>Reconnected to docs.</local-command-stdout>")
_MCP_ERROR = _typed("<local-command-stderr>failed</local-command-stderr>")
_SYSTEM_OUTPUT = {
    "type": "system",
    "subtype": "local_command",
    "content": "<local-command-stdout>Not enough messages to compact.</local-command-stdout>",
}
_COMPACT = _typed("<command-name>/compact</command-name>")
_SUMMARY = _typed("This session is being continued", isCompactSummary=True)
_SKILL = _typed(
    "<command-message>simplify</command-message>\n<command-name>/simplify</command-name>"
)
_FORGED = _assistant({"type": "text", "text": "<local-command-stdout>x</local-command-stdout>"})


@pytest.mark.parametrize(
    ("records", "state"),
    [
        ([_PROMPT, _FINAL, _CAVEAT, _MCP, _MCP_OUTPUT], TurnState.ENDED),
        ([_PROMPT, _FINAL, _CAVEAT, _MCP, _MCP_OUTPUT, _MCP_ERROR], TurnState.ENDED),
        ([_PROMPT, _FINAL, _MCP, _MCP_OUTPUT, _MCP, _MCP_OUTPUT], TurnState.ENDED),
        # Typed while a turn runs.
        ([_PROMPT, _TOOL_CALL, _TOOL_RESULT, _CAVEAT, _MCP, _MCP_OUTPUT], TurnState.OPEN),
        # A skill starts a turn, also when a command is typed before the model answers.
        ([_PROMPT, _FINAL, _SKILL], TurnState.OPEN),
        ([_PROMPT, _FINAL, _SKILL, _MCP, _MCP_OUTPUT], TurnState.OPEN),
        ([_PROMPT, _FINAL, _MCP, _MCP_OUTPUT, _PROMPT], TurnState.OPEN),
        ([_PROMPT, _FINAL, _SUMMARY, _CAVEAT, _COMPACT, _MCP_OUTPUT], TurnState.SETTLING),
        ([_PROMPT, _FINAL, _COMPACT, _SYSTEM_OUTPUT], TurnState.ENDED),
        # Before the first prompt there is no turn to hold.
        ([_CAVEAT, _MCP, _MCP_OUTPUT], TurnState.UNKNOWN),
        # Only Claude's own records count, not a reply that quotes the tag.
        ([_PROMPT, _FINAL, _FORGED], TurnState.SETTLING),
    ],
)
def test_a_command_claude_runs_itself_leaves_the_turn_as_it_was(
    tmp_path: Path, records: list[object], state: TurnState
) -> None:
    assert transcript_turn_state(_write(tmp_path / "t.jsonl", records)) is state


def _system(content: str, **fields: object) -> dict[str, object]:
    return {"type": "system", "subtype": "local_command", "content": content, **fields}


def _hidden(content: str) -> dict[str, object]:
    return _typed(content, isMeta=True)


# Recorded with Claude Code 2.1.337 and 2.1.358.
_BASH_INPUT = _typed("<bash-input>sleep 5; echo hi</bash-input>")
_BASH_OUTPUT = _typed("<bash-stdout>hi</bash-stdout><bash-stderr></bash-stderr>")
_BIG_OUTPUT = _typed(f"<bash-stdout>{'x' * 200_000}</bash-stdout><bash-stderr></bash-stderr>")
_CONTEXT = _system("<command-name>/context</command-name>")
_CONTEXT_OUTPUT = _system("<local-command-stdout>Context usage</local-command-stdout>")
_CONTEXT_NOTE = _hidden("## Context Usage\n\n**Tokens:** 17.6k / 200k")
_RENAME = _system("<command-name>/rename</command-name>")
_RENAME_OUTPUT = _system("<local-command-stdout>Session renamed to: probe</local-command-stdout>")
_RENAME_NOTE = _hidden(
    '<system-reminder>\nThe user named this session "probe".\n</system-reminder>'
)
_UNKNOWN = {"type": "system", "subtype": "informational", "content": "Unknown command: /todos"}
_GOAL = _typed("<command-name>/goal</command-name>\n<command-args>say ok</command-args>")
_GOAL_OUTPUT = _typed("<local-command-stdout>Goal set: say ok</local-command-stdout>")
_GOAL_PROMPT = _hidden("A session-scoped Stop hook is now active")
_SKILL_BODY = {**_user({"type": "text", "text": "Simplify the changed code."}), "isMeta": True}
_DONE = [_PROMPT, _FINAL, {"type": "system", "subtype": "turn_duration"}]


@pytest.mark.parametrize(
    ("records", "state"),
    [
        # "respondToBashCommands": false: no reply follows, and the caveat says so.
        ([*_DONE, _CAVEAT, _BASH_INPUT, _BASH_OUTPUT], TurnState.ENDED),
        ([*_DONE, _CAVEAT, _BASH_INPUT, _BIG_OUTPUT], TurnState.ENDED),
        ([_CAVEAT, _BASH_INPUT, _BASH_OUTPUT], TurnState.UNKNOWN),
        ([_PROMPT, _TOOL_CALL, _CAVEAT, _BASH_INPUT, _BASH_OUTPUT], TurnState.OPEN),
        # Claude Code's default: the model answers a "!" command.
        ([*_DONE, _BASH_INPUT, _BASH_OUTPUT], TurnState.OPEN),
        ([_BASH_INPUT, _BASH_OUTPUT], TurnState.OPEN),
        ([*_DONE, _BASH_INPUT, _BASH_OUTPUT, _FINAL], TurnState.ENDED),
        # Commands whose output Claude notes for the model without asking it anything.
        ([*_DONE, _CONTEXT, _CONTEXT_OUTPUT, _CONTEXT_NOTE], TurnState.ENDED),
        ([*_DONE, _RENAME, _RENAME_OUTPUT, _RENAME_NOTE], TurnState.ENDED),
        ([_PROMPT, _TOOL_CALL, _RENAME, _RENAME_OUTPUT, _RENAME_NOTE], TurnState.OPEN),
        ([_CONTEXT, _CONTEXT_OUTPUT, _CONTEXT_NOTE], TurnState.UNKNOWN),
        # A hidden record that asks the model for a reply.
        ([*_DONE, _GOAL, _GOAL_OUTPUT, _GOAL_PROMPT], TurnState.OPEN),
        ([*_DONE, _SKILL, _SKILL_BODY], TurnState.OPEN),
        ([_SKILL_BODY], TurnState.OPEN),
    ],
)
def test_a_command_that_starts_no_turn_does_not_keep_it_open(
    tmp_path: Path, records: list[object], state: TurnState
) -> None:
    assert transcript_turn_state(_write(tmp_path / "t.jsonl", records)) is state


@pytest.mark.parametrize(
    ("message", "written"),
    [
        ("!sleep 5; echo hi", [_CAVEAT, _BASH_INPUT, _BASH_OUTPUT]),
        ("/context", [_CONTEXT, _CONTEXT_OUTPUT, _CONTEXT_NOTE]),
        ("/rename probe", [_RENAME, _RENAME_OUTPUT, _RENAME_NOTE]),
        ("/color red", [_system("<command-name>/color</command-name>"), _SYSTEM_OUTPUT]),
        ("/todos", [_UNKNOWN]),
    ],
)
def test_a_sent_command_without_a_turn_is_idle_once_claude_wrote_it(
    tmp_path: Path, message: str, written: list[object]
) -> None:
    key = str(tmp_path)
    path = _write(tmp_path / "t.jsonl", _DONE)
    deliver = _marked_delivery(path, lambda *_args, **_kwargs: None)
    deliver(tmp_path, "/tmp/sock", "main", text=message, needle=message)
    assert should_hold_idle(path, submit_key=key) is True  # nothing written while it runs
    _append(path, *written)
    assert should_hold_idle(path, submit_key=key) is False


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


def _append(path: Path, *records: object) -> None:
    with path.open("a", encoding="utf-8") as handle:
        handle.write("".join(json.dumps(r) + "\n" for r in records))


def test_submitted_prompt_holds_idle_until_the_transcript_shows_it(tmp_path: Path) -> None:
    """Recorded sequence: submit, early idle reports, transcript update, tool call, end."""
    key = str(tmp_path)
    path = _write(tmp_path / "t.jsonl", [_PROMPT, _FINAL])  # previous turn ended
    assert should_hold_idle(path, submit_key=key) is False

    note_prompt_submitted(key, path, now=100.0)
    assert prompt_submit_pending(key, path, now=100.5) is True  # idle before transcript update
    assert prompt_submit_pending(key, path, now=102.0) is True
    _append(path, {"type": "file-history-snapshot"})  # bookkeeping is not the prompt
    assert prompt_submit_pending(key, path, now=103.0) is True

    _append(path, _PROMPT)  # transcript update: the existing hold logic takes over
    assert prompt_submit_pending(key, path, now=104.0) is False
    _append(path, _TOOL_CALL)
    assert should_hold_idle(path, submit_key=key) is True
    _append(path, _TOOL_RESULT, _FINAL)
    assert should_hold_idle(path, submit_key=key) is False


def test_fast_reply_between_polls_does_not_pin_the_status(tmp_path: Path) -> None:
    key = str(tmp_path)
    path = _write(tmp_path / "t.jsonl", [_PROMPT, _FINAL])
    note_prompt_submitted(key, path, now=0.0)
    _append(path, _PROMPT, _FINAL)  # whole turn written before the next poll
    assert prompt_submit_pending(key, path, now=1.0) is False


def test_lost_delivery_stops_holding_after_the_cap(tmp_path: Path) -> None:
    key = str(tmp_path)
    path = _write(tmp_path / "t.jsonl", [_PROMPT, _FINAL])
    note_prompt_submitted(key, path, now=0.0)
    assert prompt_submit_pending(key, path, now=SUBMIT_PENDING_SECONDS - 0.1) is True
    assert prompt_submit_pending(key, path, now=SUBMIT_PENDING_SECONDS) is False
    assert prompt_submit_pending(key, path, now=1.0) is False  # mark is gone


def test_failed_delivery_clears_the_mark(tmp_path: Path) -> None:
    key = str(tmp_path)
    path = _write(tmp_path / "t.jsonl", [_PROMPT, _FINAL])
    note_prompt_submitted(key, path)
    clear_prompt_submitted(key)
    assert should_hold_idle(path, submit_key=key) is False


def test_first_message_before_the_transcript_exists(tmp_path: Path) -> None:
    key = str(tmp_path)
    note_prompt_submitted(key, None, now=0.0)
    assert prompt_submit_pending(key, None, now=1.0) is True
    path = _write(tmp_path / "t.jsonl", [_PROMPT])
    assert prompt_submit_pending(key, path, now=2.0) is False


def test_cold_start_idle_before_the_queued_message_is_pasted(tmp_path: Path) -> None:
    """Recorded sequence: accept, TUI idle, busy, paste, UserPromptSubmit, transcript."""
    key = str(tmp_path)
    note_prompt_submitted(key, None, now=0.0, cap=ACCEPTED_PENDING_SECONDS)  # accepted
    assert prompt_submit_pending(key, None, now=0.01) is True  # TUI started: status idle
    assert prompt_submit_pending(key, None, now=0.6) is True  # status busy, not pasted yet
    # The cold start takes longer than the paste cap; acceptance keeps holding.
    assert prompt_submit_pending(key, None, now=SUBMIT_PENDING_SECONDS + 5) is True

    path = tmp_path / "t.jsonl"  # transcript path reported with the first hook
    note_prompt_submitted(key, None, now=20.0)  # paste: cap restarts, offset is kept
    assert prompt_submit_pending(key, path, now=20.5) is True  # no transcript file yet
    _write(path, [_PROMPT])
    assert prompt_submit_pending(key, path, now=21.0) is False
    _append(path, _TOOL_CALL)
    assert should_hold_idle(path, submit_key=key) is True


def test_accepted_message_that_never_arrives_stops_holding(tmp_path: Path) -> None:
    key = str(tmp_path)
    note_prompt_submitted(key, None, now=0.0, cap=ACCEPTED_PENDING_SECONDS)
    assert prompt_submit_pending(key, None, now=ACCEPTED_PENDING_SECONDS - 0.1) is True
    assert prompt_submit_pending(key, None, now=ACCEPTED_PENDING_SECONDS) is False


def test_paste_keeps_the_offset_of_a_live_acceptance(tmp_path: Path) -> None:
    key = str(tmp_path)
    path = _write(tmp_path / "t.jsonl", [_PROMPT, _FINAL])
    note_prompt_submitted(key, path, now=0.0, cap=ACCEPTED_PENDING_SECONDS)
    _append(path, _PROMPT)  # the prompt lands between acceptance and the paste mark
    note_prompt_submitted(key, path, now=1.0)
    assert prompt_submit_pending(key, path, now=1.5) is False


@pytest.mark.parametrize("pasted", [False, True])
def test_a_command_ahead_of_an_accepted_message_does_not_show_it(
    tmp_path: Path, pasted: bool
) -> None:
    """A routed ``/model`` or a terminal ``/mcp`` is recorded before the message is."""
    key = str(tmp_path)
    path = _write(tmp_path / "t.jsonl", [_PROMPT, _FINAL])
    note_prompt_submitted(key, path, now=0.0, cap=ACCEPTED_PENDING_SECONDS)
    _append(path, _CAVEAT, _MCP, _MCP_OUTPUT)
    if pasted:
        note_prompt_submitted(key, path, now=1.0)
    assert prompt_submit_pending(key, path, now=2.0) is True
    _append(path, _PROMPT)
    assert prompt_submit_pending(key, path, now=3.0) is False


def test_a_command_sent_as_the_message_shows_at_once(tmp_path: Path) -> None:
    key = str(tmp_path)
    path = _write(tmp_path / "t.jsonl", [_PROMPT, _FINAL])
    note_prompt_submitted(key, path, cap=ACCEPTED_PENDING_SECONDS)
    _append(path, _MCP, _MCP_OUTPUT)  # typed ahead of it
    deliver = _marked_delivery(path, lambda *_args, **_kwargs: None)
    deliver(tmp_path, "/tmp/sock", "main", text="/compact", needle="/compact")
    assert should_hold_idle(path, submit_key=key) is True
    _append(path, _COMPACT, _SYSTEM_OUTPUT)
    assert should_hold_idle(path, submit_key=key) is False


def test_other_sessions_are_not_held(tmp_path: Path) -> None:
    path = _write(tmp_path / "t.jsonl", [_PROMPT, _FINAL])
    note_prompt_submitted("a", path)
    assert should_hold_idle(path, submit_key="b") is False
    clear_prompt_submitted("a")


def _marked_delivery(path: Path, deliver: Callable[..., None]) -> Callable[..., None]:
    bridge = SimpleNamespace(read_transcript_path=lambda _dir: path)
    return wrap_paste_and_submit(deliver, bridge)


def test_delivery_marks_the_turn_before_the_paste(tmp_path: Path) -> None:
    key = str(tmp_path)
    path = _write(tmp_path / "t.jsonl", [_PROMPT, _FINAL])
    pending_during_paste: list[bool] = []

    def deliver(*_args: object, **_kwargs: object) -> None:
        pending_during_paste.append(prompt_submit_pending(key, path))

    _marked_delivery(path, deliver)(tmp_path, "/tmp/sock", "main", text="hi", needle="hi")

    assert pending_during_paste == [True]
    assert prompt_submit_pending(key, path) is True
    clear_prompt_submitted(key)


def test_failed_delivery_through_the_seam_clears_the_mark(tmp_path: Path) -> None:
    key = str(tmp_path)
    path = _write(tmp_path / "t.jsonl", [_PROMPT, _FINAL])

    def deliver(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("paste failed")

    with pytest.raises(RuntimeError, match="paste failed"):
        _marked_delivery(path, deliver)(tmp_path, "/tmp/sock", "main", text="hi", needle="hi")

    assert prompt_submit_pending(key, path) is False


def test_the_bridge_delivers_through_the_turn_mark() -> None:
    from omnigent._fork import patches
    from omnigent.harnesses.claude_native import bridge

    delivery = bridge._paste_and_submit
    assert Path(delivery.__code__.co_filename).name == "claude_native_turn_end.py"
    assert hasattr(delivery, patches._ORIGINAL_ATTR)


def test_a_turn_that_left_a_shell_running_reads_idle(tmp_path: Path) -> None:
    """Claude keeps reporting working for the shell; its status file says no turn runs."""
    report_path = tmp_path / "program-status.json"
    (tmp_path / "sessions").mkdir()
    status_path = tmp_path / "sessions" / "4242.json"
    published: list[str] = []
    background: list[bool] = []
    agent_after_turn = [False]
    writes = [0]

    def on_status(status: str, _reason: str | None) -> None:
        published.append(status)

    def write(file: str, state: str, **more: str) -> None:
        status_path.write_text(
            json.dumps({"pid": 4242, "sessionId": "s", "kind": "interactive", "status": file})
        )
        # Each write must stay visible on a filesystem with coarse modification times.
        writes[0] += 1
        os.utime(status_path, (writes[0], writes[0]))
        report = {"state": state, "app": "claude-code", **more}
        report_path.write_text(json.dumps({"relay_pid": os.getpid(), "status": report}))

    poller = ClaudeProgramStatusPoller(
        ProgramStatusReader(report_path),
        SessionStatusPoller(
            on_status=on_status,
            pane_pid_getter=lambda: 4242,
            session_id_getter=lambda: "s",
            config_dir=tmp_path,
            on_background=background.append,
        ),
        on_status,
        background_agents_after_turn=lambda: agent_after_turn[0],
    )

    def step(file: str, state: str, **more: str) -> str:
        write(file, state, **more)
        # The second tick sees the file that the first one read.
        poller.tick()
        poller.tick()
        return published[-1]

    assert step("busy", "working") == "running"
    assert step("shell", "working", message="1 shell still running") == "idle"
    assert background == [True]
    assert poller.reports_idle is True
    # A new turn: the report turns working before the file reads busy.
    before = len(published)
    step("shell", "working")
    assert len(published) == before
    assert step("busy", "working") == "running"
    # A permission question is never read as done.
    assert step("shell", "blocked", kind="permission") == "running"
    agent_after_turn[0] = True
    assert step("shell", "working") == "waiting"
