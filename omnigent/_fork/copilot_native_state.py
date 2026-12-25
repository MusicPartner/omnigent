"""Native Copilot: where the mirror stands in ``events.jsonl``, and what its records say.

Copilot takes a withdrawn turn out of the file again, and a relaunch goes on in the same
file, so a byte offset alone does not name a position. The last record that was posted does:
reading goes on behind it, and starts at the top of a recording that holds none of them.
"""

from __future__ import annotations

import functools
import json
from collections.abc import Callable, Collection, Iterator
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from omnigent._fork.patches import Patch, register

if TYPE_CHECKING:
    from omnigent.harnesses.copilot_native.forwarder import _ForwardAction

_FORWARDER = "omnigent.harnesses.copilot_native.forwarder"
# A record ends with its id, timestamp and parent id, so this much tells two records apart.
_TAIL_BYTES = 256


@dataclass
class _Turn:
    """The main agent's turn after the records read so far.

    :param response_id: Names the open turn on all its status edges; ``""`` between turns.
    :param answered: The last message asked for no tool, so the next ``turn_end`` is final.
    :param open_calls: Tool calls without a result record.
    :param tail: The last bytes read, to notice that the file was cut.
    """

    response_id: str = ""
    answered: bool = False
    open_calls: tuple[str, ...] = ()
    tail: bytes = b""


def _read_bytes(path: Path, start: int, size: int = -1) -> bytes:
    with open(path, "rb") as log:
        log.seek(start)
        return log.read(size)


def _records(data: bytes, start: int = 0) -> Iterator[tuple[int, dict[str, Any]]]:
    """Yield each complete record that has an id, with the file offset behind it."""
    for line in data[: data.rfind(b"\n") + 1].splitlines(keepends=True):
        start += len(line)
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict) and isinstance(record.get("id"), str):
            yield start, record


def _follow(
    module: Any, turn: _Turn, record: dict[str, Any], mirrored: _ForwardAction | None, agent: str
) -> list[_ForwardAction]:
    """Move *turn* past *record* and return what to post for it.

    :param mirrored: What upstream maps the record to, if anything.
    """
    # A sub-agent writes to the same file; its records say nothing about this turn.
    if record.get("agentId"):
        return []
    kind, uuid = record.get("type"), record["id"]
    data = record.get("data")
    data = data if isinstance(data, dict) else {}
    post = [mirrored] if mirrored is not None else []
    call_id = data.get("toolCallId")

    if kind == "assistant.turn_start":
        # One turn has a start and an end record per model call.
        turn.answered = False
        if not turn.response_id:
            turn.response_id = f"copilot:{uuid}"
            post = [module._TerminalStatus(uuid, "running", None, turn.response_id)]
    elif kind == "assistant.message":
        turn.answered = not data.get("toolRequests")
    elif kind == "tool.execution_start" and isinstance(call_id, str):
        turn.open_calls += (call_id,)
    elif kind == "tool.execution_complete":
        turn.open_calls = tuple(call for call in turn.open_calls if call != call_id)
    elif kind == "assistant.turn_end" and not turn.answered:
        # More model calls follow, or the record that says how the turn ended.
        return []
    elif kind in ("assistant.turn_end", "session.error"):
        post = _end(turn, post)
    elif kind in ("abort", "session.shutdown", "session.resume"):
        # The calls that ran then get no result record. A resume follows a killed CLI, whose
        # stop the runner has reported.
        interrupted = {"error": {"message": "Interrupted."}}
        closed = [
            module._tool_event_to_item(
                "tool.execution_complete",
                f"{uuid}:{call}",
                {"toolCallId": call, **interrupted},
                agent,
            )
            for call in turn.open_calls
        ]
        turn.open_calls = ()
        if kind == "abort":
            post = [module._TerminalStatus(uuid, "idle", None, f"copilot:{uuid}")]
        post = closed + _end(turn, post)
    return post


def _end(turn: _Turn, post: list[Any]) -> list[Any]:
    """Close *turn*; its last status carries the id its ``running`` had."""
    if turn.response_id:
        post = [replace(status, response_id=turn.response_id) for status in post]
    turn.response_id, turn.answered = "", False
    return post


def wrap_read_new_forward_events(original: Callable[..., Any], module: Any) -> Callable[..., Any]:
    """Read from behind the last posted record, and report turns instead of model calls."""
    # Per recording, the turn at the offsets the caller can ask for next: the new one, or
    # the same again when posting failed.
    known: dict[Path, dict[int, _Turn | None]] = {}

    @functools.wraps(original)
    def read(
        events_file: Path,
        offset: int,
        seen: Collection[str],
        agent_name: str,
        last_assistant_text: str,
    ) -> tuple[list[_ForwardAction], int, str]:
        before = known.get(events_file, {}).get(offset) if offset else None
        post: list[_ForwardAction] = []
        try:
            if before is not None and before.tail == _read_bytes(
                events_file, max(0, offset - len(before.tail)), len(before.tail)
            ):
                start, turn = offset, replace(before)
            else:
                data = _read_bytes(events_file, 0)
                records = list(_records(data))
                start = max((end for end, record in records if record["id"] in seen), default=0)
                turn = _Turn(tail=data[max(0, start - _TAIL_BYTES) : start])
                for end, record in records:
                    if end <= start:
                        _follow(module, turn, record, None, agent_name)
                if before is not None and before.response_id not in ("", turn.response_id):
                    # The open turn was withdrawn and leaves no record of its end.
                    uuid = f"{before.response_id}:withdrawn"
                    post.append(module._TerminalStatus(uuid, "idle", None, before.response_id))
            actions, end, text = original(
                events_file, start, seen, agent_name, last_assistant_text
            )
            fresh = _read_bytes(events_file, start, end - start)
        except OSError:
            return [], offset, last_assistant_text
        mirrored = {action.uuid: action for action in actions}
        for _, record in _records(fresh, start):
            post += _follow(module, turn, record, mirrored.pop(record["id"], None), agent_name)
        turn.tail = (turn.tail + fresh)[-_TAIL_BYTES:]
        known[events_file] = {offset: before, end: turn}
        return [action for action in post if action.uuid not in seen], end, text

    return read


def wrap_clear_copilot_bridge_state(
    original: Callable[..., None], module: Any
) -> Callable[..., None]:
    """Forget the offset for a relaunch, but not what was posted."""

    @functools.wraps(original)
    def clear(bridge_dir: Path) -> None:
        state = module._read_state(bridge_dir)
        original(bridge_dir)
        if state.seen_uuids:
            module._write_state(bridge_dir, replace(state, offset=0, last_assistant_text=""))

    return clear


register(
    Patch(
        _FORWARDER,
        "_read_new_forward_events",
        wrap_read_new_forward_events,
        "942e4e34e649ccb7",
        "find the place in a recording that shrank or was resumed, and report whole turns",
    )
)
register(
    Patch(
        _FORWARDER,
        "clear_copilot_bridge_state",
        wrap_clear_copilot_bridge_state,
        "fff4858dbe673f9f",
        "keep the ids of posted records, so a relaunch does not post the chat again",
    )
)
