"""Decide from Claude's transcript whether an ``idle`` report really ends the turn.

Claude's status file and OSC report can read ``idle`` in the gap between a tool
result and the model's next request. API clients that wait for ``idle`` then stop
early. The transcript tail tells the two cases apart: a pending tool call, a
tool result nobody answered yet, or an assistant text still being followed by
more output means the turn is open; an assistant record that ends the turn, or a
user interrupt, means it is over. A reply whose end marker is not written yet
settles after a few seconds without transcript writes. A command that asks the
model nothing (``/context``, a ``!`` command with its reply switched off) leaves
the turn as it was. :class:`ClaudeIdleHold` applies this to one terminal's status
reports.

The opposite also happens: from about Claude Code 2.1.337, the turn that starts a background
command keeps reporting ``working`` over OSC 7501 until the command ends. Claude's status file
reads ``shell`` then, its own word for "no turn runs, a shell does", so
:func:`wrap_program_status_poller` reads that ``working`` as ``done``.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import json
import logging
import os
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from omnigent.runner.resource_registry import SessionResourceRegistry

_logger = logging.getLogger(__name__)

# Bytes read from the end of the transcript; one record can be larger, so the
# window grows until a complete record is seen or the cap is reached.
_TAIL_BYTES = 64 * 1024
_MAX_TAIL_BYTES = 4 * 1024 * 1024
# Seconds without transcript writes after which an unmarked assistant reply is
# treated as the end of the turn.
SETTLE_SECONDS = 3.0
# Longest an idle report is held; Claude cannot stay silent this long mid-turn.
MAX_HOLD_SECONDS = 60.0
# Longest an idle report is held for a submitted message the transcript does not show.
SUBMIT_PENDING_SECONDS = 15.0
# Same, counted from the runner accepting the message: a cold start can take 10-20 s
# before the message is pasted.
ACCEPTED_PENDING_SECONDS = 60.0
# How often a finished turn's "working" is read again: Claude may go on by itself before its
# transcript shows the new prompt, or much later when another Stop hook blocks the stop.
REPLAY_RECHECK_SECONDS = 1.0
REPLAY_RECHECK_SLOW_SECONDS = 5.0
# Seconds after the last transcript write from which the slow interval is enough.
REPLAY_RECHECK_WINDOW_SECONDS = 15.0
# Assistant stop reasons that end a turn.
_FINAL_STOP_REASONS = frozenset({"end_turn", "stop_sequence", "max_tokens", "refusal"})
# How the records of a command typed into Claude's prompt start.
_COMMAND_TAGS = ("<command-name>", "<command-message>")
_COMMAND_OUTPUT_TAGS = ("<local-command-stdout>", "<local-command-stderr>")
_COMMAND_CAVEAT_TAG = "<local-command-caveat>"
# The records of a "!" command. With the caveat before them no reply follows.
_SHELL_TAGS = ("<bash-input>", "<bash-stdout>", "<bash-stderr>")
# How Claude notes a command it does not know.
_UNKNOWN_COMMAND = "Unknown command: "


class TurnState(Enum):
    """What the transcript tail says about the main conversation."""

    ENDED = "ended"
    OPEN = "open"
    SETTLING = "settling"
    UNKNOWN = "unknown"


def _read_tail(path: Path, size: int) -> tuple[list[str], bool]:
    """Return complete trailing lines and whether the window reached the file start."""
    with path.open("rb") as handle:
        length = handle.seek(0, os.SEEK_END)
        start = max(0, length - size)
        handle.seek(start)
        data = handle.read()
    lines = data.decode("utf-8", errors="replace").split("\n")
    if start > 0:
        lines = lines[1:]  # the first line is cut mid-record
    return [line for line in lines if line.strip()], start == 0


def _blocks(record: dict[str, object]) -> list[dict[str, object]]:
    message = record.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, list):
        return []
    return [block for block in content if isinstance(block, dict)]


def _classify(record: dict[str, object]) -> TurnState | None:
    """Classify one main-conversation record, or ``None`` when it says nothing."""
    kind = record.get("type")
    if record.get("isSidechain") is True or kind not in {"user", "assistant"}:
        return None
    blocks = _blocks(record)
    types = {block.get("type") for block in blocks}
    if kind == "assistant":
        if "tool_use" in types:
            return TurnState.OPEN
        message = record.get("message")
        reason = message.get("stop_reason") if isinstance(message, dict) else None
        return TurnState.ENDED if reason in _FINAL_STOP_REASONS else TurnState.SETTLING
    if "tool_result" in types:
        return TurnState.OPEN
    if record.get("isCompactSummary") is True:
        # Claude also compacts an idle session, where nothing answers the summary.
        return TurnState.SETTLING
    if _text(record).startswith("[Request interrupted"):
        return TurnState.ENDED
    return TurnState.OPEN


def _text(record: dict[str, object]) -> str:
    """The text of a user record, or of a ``local_command`` system record."""
    message = record.get("message")
    content = message.get("content") if isinstance(message, dict) else record.get("content")
    if isinstance(content, str):
        return content.lstrip()
    return "".join(str(b.get("text", "")) for b in _blocks(record) if b.get("type") == "text")


def _last_state(lines: list[str], whole_file: bool) -> TurnState | None:
    """Classify the last conversation record, looking past commands Claude ran itself.

    ``/mcp`` and the like leave a caveat, a command and an output record that no model
    answers. A command without output is a skill, which starts a turn. Two shapes need
    the record before them: a ``!`` command gets a reply unless the caveat precedes it,
    and a hidden record right after a ``system`` command output (``/context``,
    ``/rename``) is a note of that command, else it is a prompt, such as a skill's text.
    """
    output_follows = False
    shell = note = False  # records seen whose meaning the record before them decides
    for line in reversed(lines):
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue  # a record still being written
        if not isinstance(record, dict) or record.get("isSidechain") is True:
            continue
        kind = record.get("type")
        if kind in {"user", "system", "assistant"}:
            text = "" if kind == "assistant" else _text(record)
            if note:
                if not (kind == "system" and text.startswith(_COMMAND_OUTPUT_TAGS)):
                    return TurnState.OPEN
                note = False
            if kind == "user" and text.startswith(_SHELL_TAGS):
                shell = True
                continue
            if shell:
                if not text.startswith(_COMMAND_CAVEAT_TAG):
                    return TurnState.OPEN
                shell = False
                continue
            if text.startswith(_COMMAND_OUTPUT_TAGS):
                output_follows = True
                continue
            if text.startswith(_COMMAND_CAVEAT_TAG):
                continue
            if output_follows and text.startswith(_COMMAND_TAGS):
                output_follows = False
                continue
        if (state := _classify(record)) is None:
            continue
        if state is TurnState.OPEN and record.get("isMeta") is True:
            note = True
            continue
        return state
    # A window that starts later may still hold the record that decides.
    return TurnState.OPEN if whole_file and (shell or note) else None


def transcript_turn_state(path: Path) -> TurnState:
    """Classify the end of the main conversation in a Claude transcript.

    :param path: Transcript JSONL file, e.g. ``~/.claude/projects/x/session.jsonl``.
    :returns: :attr:`TurnState.UNKNOWN` when the file is unreadable or holds no
        conversation record.
    """
    size = _TAIL_BYTES
    while True:
        try:
            lines, whole_file = _read_tail(path, size)
        except OSError:
            return TurnState.UNKNOWN
        if (state := _last_state(lines, whole_file)) is not None:
            return state
        if whole_file or size >= _MAX_TAIL_BYTES:
            return TurnState.UNKNOWN
        size *= 4


@dataclass(frozen=True)
class _Submit:
    """A message the runner typed into Claude whose prompt the transcript lacks."""

    at: float
    path: Path | None
    offset: int
    cap: float
    # Where the records of a command count as the message, which is a command itself.
    command_offset: int | None = None


_submits: dict[str, _Submit] = {}
_submits_lock = threading.Lock()


def _size(path: Path | None) -> int:
    try:
        return 0 if path is None else path.stat().st_size
    except OSError:
        return 0


def note_prompt_submitted(
    key: str,
    path: Path | None,
    *,
    now: float | None = None,
    cap: float = SUBMIT_PENDING_SECONDS,
    is_command: bool = False,
) -> None:
    """Record that a message was accepted or is being submitted, before the transcript shows it.

    A later call for the same session (the paste, after the acceptance) restarts the
    cap but keeps the earlier "before the prompt" offset while that mark is still live.

    :param key: Session key, e.g. the bridge directory path.
    :param path: Transcript path when known; its current size marks "before the prompt".
    :param now: Monotonic clock override (tests).
    :param cap: Seconds the mark may hold idle reports, e.g. ``15.0``.
    :param is_command: Whether the message is a command, e.g. ``/compact``. Only then do the
        records of a command show it; else they belong to one typed ahead of the message.
    """
    at = time.monotonic() if now is None else now
    with _submits_lock:
        old = _submits.get(key)
        live = old is not None and old.path == path and at - old.at < old.cap
        offset = old.offset if old is not None and live else _size(path)
        _submits[key] = _Submit(at, path, offset, cap, _size(path) if is_command else None)


def clear_prompt_submitted(key: str) -> None:
    """Forget a submit, e.g. when delivery failed and nothing was typed."""
    with _submits_lock:
        _submits.pop(key, None)


def wrap_paste_and_submit(original: Callable[..., None], bridge: Any) -> Callable[..., None]:
    """Mark the turn open while a message is delivered, until the transcript shows it.

    :param original: The bridge's ``_paste_and_submit``.
    :param bridge: The Claude native bridge module, for ``read_transcript_path``.
    """

    @functools.wraps(original)
    def _paste_and_submit(
        bridge_dir: Path, socket_path: str, tmux_target: str, **delivery: str
    ) -> None:
        key = str(bridge_dir)
        note_prompt_submitted(
            key,
            bridge.read_transcript_path(bridge_dir),
            is_command=delivery["text"].startswith("/"),
        )
        try:
            original(bridge_dir, socket_path, tmux_target, **delivery)
        except BaseException:
            clear_prompt_submitted(key)
            raise

    return _paste_and_submit


def _is_command_record(record: dict[str, object]) -> bool:
    kind = record.get("type")
    if kind == "system" and _text(record).startswith(_UNKNOWN_COMMAND):
        return True
    return kind in {"user", "system"} and _text(record).startswith(
        (*_COMMAND_TAGS, *_COMMAND_OUTPUT_TAGS, _COMMAND_CAVEAT_TAG)
    )


def _conversation_after(path: Path, offset: int, *, commands: bool) -> bool:
    """Whether a prompt or reply, or with *commands* a command, was written after *offset*."""
    try:
        with path.open("rb") as handle:
            handle.seek(offset)
            data = handle.read()
    except OSError:
        return False
    for line in data.decode("utf-8", errors="replace").split("\n"):
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        if (
            isinstance(record, dict)
            and record.get("isSidechain") is not True
            and _is_command_record(record) is commands
            # Claude writes many commands as "system" records, which say nothing of a turn.
            and (commands or _classify(record) is not None)
        ):
            return True
    return False


def prompt_submit_pending(key: str, path: Path | None, *, now: float | None = None) -> bool:
    """Whether a submitted message has not reached the transcript yet.

    Covers the first seconds of a turn: Claude reports ``idle`` before its transcript
    holds the new prompt, so the transcript still looks ended. The mark ends when the
    transcript shows a conversation record after the submit, or after
    :data:`SUBMIT_PENDING_SECONDS` so a lost delivery cannot pin ``running``. A ``/model``
    typed ahead of the message does not end it.

    :param key: Session key given to :func:`note_prompt_submitted`.
    :param path: Transcript path from the bridge state, or ``None`` when unknown.
    :param now: Monotonic clock override (tests).
    """
    with _submits_lock:
        mark = _submits.get(key)
    if mark is None:
        return False
    expired = (time.monotonic() if now is None else now) - mark.at >= mark.cap
    same = path == mark.path
    shown = path is not None and (
        _conversation_after(path, mark.offset if same else 0, commands=False)
        or (
            mark.command_offset is not None
            and _conversation_after(path, mark.command_offset if same else 0, commands=True)
        )
    )
    if expired or shown:
        with _submits_lock:
            if _submits.get(key) is mark:
                del _submits[key]
        return False
    return True


def should_hold_idle(
    path: Path | None, *, now: float | None = None, submit_key: str | None = None
) -> bool:
    """Whether an ``idle`` report should wait because the turn is still open.

    :param path: Transcript path from the bridge state, or ``None`` when unknown.
    :param now: Wall clock override (tests); :func:`time.time` when ``None``.
    :param submit_key: Session key of a message submitted by the runner; an idle
        report is held until the transcript shows its prompt (see
        :func:`prompt_submit_pending`).
    :returns: ``True`` to hold the idle edge; unknown evidence never holds it.
    """
    if submit_key is not None and prompt_submit_pending(submit_key, path):
        return True
    if path is None:
        return False
    state = transcript_turn_state(path)
    if state is TurnState.OPEN:
        return True
    if state is not TurnState.SETTLING:
        return False
    try:
        age = (time.time() if now is None else now) - path.stat().st_mtime
    except OSError:
        return False
    return age < SETTLE_SECONDS


def note_turn_started(session_id: str) -> None:
    """Mark the turn open: a cold-started TUI reports idle before the message is pasted."""
    with contextlib.suppress(Exception):
        from omnigent.harnesses.claude_native.bridge import (
            bridge_dir_for_conversation_id,
            read_transcript_path,
        )

        bridge_dir = bridge_dir_for_conversation_id(session_id)
        note_prompt_submitted(
            str(bridge_dir), read_transcript_path(bridge_dir), cap=ACCEPTED_PENDING_SECONDS
        )


def _read_again(poller: Any) -> None:
    """Do what ``poller.resync()`` does, without its INFO line on every repeat."""
    _logger.debug("Reading Claude's status again after its turn ended")
    for source in (poller, getattr(poller, "_fallback", None)):
        if source is not None:
            with source._resync_lock:
                source._resync_requested = True


class _ShellAwareReader:
    """A terminal's OSC reports, reading ``working`` as ``done`` while only a shell runs."""

    def __init__(
        self, reader: Any, fallback: Any, background_agents: Callable[[], bool] | None
    ) -> None:
        self._reader = reader
        self._fallback = fallback
        self._background_agents = background_agents

    @property
    def status(self) -> Any:
        report = self._reader.status
        file = self._fallback._last_status
        if (
            report is None
            or report.state != "working"
            or file is None
            or file.raw_status != "shell"
            # A background agent that outlives the turn still reads as waiting.
            or (self._background_agents is not None and self._background_agents())
        ):
            return report
        # Without the message, so a new turn republishes nothing until the file reads busy.
        return replace(report, state="done", id=None, kind=None, message=None)


def wrap_program_status_poller(original: Callable[..., None], _module: Any) -> Callable[..., None]:
    """Give ``ClaudeProgramStatusPoller`` a reader that knows a shell from a turn."""

    @functools.wraps(original)
    def __init__(self: Any, reader: Any, fallback: Any, *args: Any, **kwargs: Any) -> None:
        original(self, reader, fallback, *args, **kwargs)
        self._reader = _ShellAwareReader(reader, fallback, self._background_agents_after_turn)

    return __init__


class ClaudeIdleHold:
    """Hold one Claude terminal's ``idle`` report until its transcript shows the turn ended.

    The pane also goes quiet between a tool result and the model's next request, and
    before a cold-started TUI has the first message pasted.
    """

    def __init__(
        self,
        registry: SessionResourceRegistry,
        session_id: str,
        loop: asyncio.AbstractEventLoop,
        resource_role: str | None,
        publish: Callable[..., None],
    ) -> None:
        self._registry = registry
        self._session_id = session_id
        self._loop = loop
        self._resource_role = resource_role
        self._publish = publish
        self._token = 0
        self._since: float | None = None
        # The last status the terminal's own source reported; pane activity is not one.
        self._reported: str | None = None

    def holds(
        self,
        status: str,
        blocked_on: str | None,
        observation: tuple[object, ...] | None,
        record_activity: bool,
        replay_activity_epoch: int | None,
    ) -> bool:
        """Return whether to drop this report; a held ``idle`` is published again later.

        A "running" is checked when it repeats an unchanged report, and when it changes
        only its message: the source has reported no end since its last "running". A new
        turn after a reported end is published at once.
        """
        unended = False
        if record_activity:
            unended = self._reported == "running"
            self._reported = status
        if (
            (status, blocked_on) == ("running", None)
            and (replay_activity_epoch is not None or unended)
            and self._repeats_ended_turn()
        ):
            return True
        if status != "idle":
            self._token += 1
            self._since = None
            return False
        from omnigent.runner.resource_registry import CLAUDE_NATIVE_TERMINAL_ROLE

        if replay_activity_epoch is not None or self._resource_role != CLAUDE_NATIVE_TERMINAL_ROLE:
            return False
        return self._still_working(blocked_on, observation, submit_only=not record_activity)

    def _transcript(self) -> tuple[str, Path | None]:
        """The session's submit key and transcript path."""
        from omnigent.harnesses.claude_native.bridge import (
            bridge_dir_for_conversation_id,
            read_transcript_path,
        )

        bridge_dir = bridge_dir_for_conversation_id(self._session_id)
        return str(bridge_dir), read_transcript_path(bridge_dir)

    def _repeats_ended_turn(self) -> bool:
        """Whether a ``working`` is only the turn that the Stop hook just ended.

        Claude runs the hook before it reports done. After a reconnect no idle is published,
        so the report then passes. So it does after a later hook, such as the one that starts
        a queued ``/compact``. A dropped report is read again for as long as Claude says so.
        """
        from omnigent.harnesses.claude_native.forwarder import _last_observer_hook_name

        if self._registry._published_status_edge(self._session_id) != ("idle", None):
            return False
        try:
            key, transcript = self._transcript()
            if (
                transcript is None
                or _last_observer_hook_name(Path(key)) != "Stop"
                or prompt_submit_pending(key, transcript)
                or transcript_turn_state(transcript) is not TurnState.ENDED
            ):
                return False
            age = time.time() - transcript.stat().st_mtime
        except Exception:  # noqa: BLE001 - unreadable evidence never drops the status
            return False
        poller = self._registry._status_pollers.get(self._session_id)
        if poller is not None:
            recent = age < REPLAY_RECHECK_WINDOW_SECONDS
            delay = REPLAY_RECHECK_SECONDS if recent else REPLAY_RECHECK_SLOW_SECONDS
            # A changed report arrives on the watcher thread.
            self._loop.call_soon_threadsafe(self._loop.call_later, delay, _read_again, poller)
        return True

    def _still_working(
        self,
        blocked_on: str | None,
        observation: tuple[object, ...] | None,
        *,
        submit_only: bool,
    ) -> bool:
        now = time.monotonic()
        since = self._since
        if not self._registry.session_turn_is_active(self._session_id) or (
            since is not None and now - since >= MAX_HOLD_SECONDS
        ):
            self._since = None
            return False
        try:
            key, transcript = self._transcript()
            holding = (
                prompt_submit_pending(key, transcript)
                if submit_only
                else should_hold_idle(transcript, submit_key=key)
            )
        except Exception:  # noqa: BLE001 - unreadable evidence never holds the status
            holding = False
        if not holding:
            self._since = None
            return False
        if since is None:
            self._since = now
        token = self._token

        def recheck() -> None:
            if self._token == token:
                self._publish("idle", blocked_on, record_activity=True, observation=observation)

        self._loop.call_soon_threadsafe(self._loop.call_later, 0.5, recheck)
        return True
