"""Decide from Claude's transcript whether an ``idle`` report really ends the turn.

Claude's status file and OSC report can read ``idle`` in the gap between a tool
result and the model's next request. API clients that wait for ``idle`` then stop
early. The transcript tail tells the two cases apart: a pending tool call, a
tool result nobody answered yet, or an assistant text still being followed by
more output means the turn is open; an assistant record that ends the turn, or a
user interrupt, means it is over. A reply whose end marker is not written yet
settles after a few seconds without transcript writes.
"""

from __future__ import annotations

import json
import os
import time
from enum import Enum
from pathlib import Path

# Bytes read from the end of the transcript; one record can be larger, so the
# window grows until a complete record is seen or the cap is reached.
_TAIL_BYTES = 64 * 1024
_MAX_TAIL_BYTES = 4 * 1024 * 1024
# Seconds without transcript writes after which an unmarked assistant reply is
# treated as the end of the turn.
SETTLE_SECONDS = 3.0
# Longest an idle report is held; Claude cannot stay silent this long mid-turn.
MAX_HOLD_SECONDS = 60.0
# Assistant stop reasons that end a turn.
_FINAL_STOP_REASONS = frozenset({"end_turn", "stop_sequence", "max_tokens", "refusal"})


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
    text = "".join(str(block.get("text", "")) for block in blocks if block.get("type") == "text")
    if text.startswith("[Request interrupted"):
        return TurnState.ENDED
    return TurnState.OPEN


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
        for line in reversed(lines):
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue  # a record still being written
            if isinstance(record, dict) and (state := _classify(record)) is not None:
                return state
        if whole_file or size >= _MAX_TAIL_BYTES:
            return TurnState.UNKNOWN
        size *= 4


def should_hold_idle(path: Path | None, *, now: float | None = None) -> bool:
    """Whether an ``idle`` report should wait because the turn is still open.

    :param path: Transcript path from the bridge state, or ``None`` when unknown.
    :param now: Wall clock override (tests); :func:`time.time` when ``None``.
    :returns: ``True`` to hold the idle edge; unknown evidence never holds it.
    """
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
