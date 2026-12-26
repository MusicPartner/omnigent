"""Native Copilot: where the mirror stands in ``events.jsonl``, and what its records say.

Copilot takes a withdrawn turn out of the file again, and a relaunch goes on in the same
file, so a byte offset alone does not name a position. The last record that was posted does:
reading goes on behind it, and starts at the top of a recording that holds none of them.
The position is lost with the bridge folder, which an archive or a stopped side chat also
removes: a launch without one takes the records already in the file as posted.
"""

from __future__ import annotations

import functools
import json
from collections.abc import Awaitable, Callable, Collection, Mapping
from dataclasses import dataclass, replace
from itertools import zip_longest
from pathlib import Path
from typing import TYPE_CHECKING, Any

from omnigent._fork.patches import Patch, register

if TYPE_CHECKING:
    from omnigent.harnesses.copilot_native.forwarder import (
        _ForwardAction,
        _ForwardState,
        _UsageRecord,
    )

_FORWARDER = "omnigent.harnesses.copilot_native.forwarder"
# A record ends with its id, timestamp and parent id, so this much tells two records apart.
_TAIL_BYTES = 256


@dataclass
class _Turn:
    """The main agent's turn after the records read so far.

    :param response_id: Names the open turn on all its status edges; ``""`` between turns.
    :param answered: Whether this model call answered, so its ``turn_end`` is final; ``None``
        before its first message.
    :param open_calls: Tool calls without a result record.
    :param tail: The last bytes read, to notice that the file was cut.
    """

    response_id: str = ""
    answered: bool | None = None
    open_calls: tuple[str, ...] = ()
    tail: bytes = b""


def _read_bytes(path: Path, start: int, size: int = -1) -> bytes:
    with open(path, "rb") as log:
        log.seek(start)
        return log.read(size)


def _records(
    data: bytes, start: int = 0, *, sub_agents: bool = False
) -> list[tuple[int, dict[str, Any]]]:
    """Return the main agent's complete records, each with the file offset behind it.

    :param sub_agents: Also return the records of sub-agents, which write to the same file.
        They say nothing about the main agent's turn.
    """
    records = []
    for line in data[: data.rfind(b"\n") + 1].splitlines(keepends=True):
        start += len(line)
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if (
            isinstance(record, dict)
            and isinstance(record.get("id"), str)
            and (sub_agents or not record.get("agentId"))
        ):
            records.append((start, record))
    return records


def _follow_all(
    module: Any,
    turn: _Turn,
    records: list[dict[str, Any]],
    mirrored: Mapping[str, _ForwardAction],
    agent: str,
) -> list[_ForwardAction]:
    """Move *turn* past *records* and return what to post for them.

    :param mirrored: What upstream maps a record to, by record id.
    """
    post: list[_ForwardAction] = []
    for record, following in zip_longest(records, records[1:]):
        failed = following is not None and following.get("type") == "session.error"
        post += _follow(module, turn, record, failed, mirrored.get(record["id"]), agent)
    return post


def _follow(
    module: Any,
    turn: _Turn,
    record: dict[str, Any],
    failed: bool,
    mirrored: _ForwardAction | None,
    agent: str,
) -> list[_ForwardAction]:
    """Move *turn* past *record* and return what to post for it.

    :param failed: The next record is the error that ends the turn.
    :param mirrored: What upstream maps the record to, if anything.
    """
    kind, uuid = record.get("type"), record["id"]
    data = record.get("data")
    data = data if isinstance(data, dict) else {}
    post = [mirrored] if mirrored is not None else []
    call_id = data.get("toolCallId")

    if kind == "assistant.turn_start":
        # One turn has a start and an end record per model call.
        turn.answered = None
        if not turn.response_id:
            turn.response_id = f"copilot:{uuid}"
            post = [module._TerminalStatus(uuid, "running", None, turn.response_id)]
    elif kind == "assistant.message":
        # One answer can come as several messages, and any of them can ask for a tool.
        turn.answered = turn.answered is not False and not data.get("toolRequests")
    elif kind == "session.task_complete":
        # Autopilot answers with a tool call and writes no message after it.
        turn.answered = True
    elif kind == "tool.execution_start" and isinstance(call_id, str):
        turn.open_calls += (call_id,)
    elif kind == "tool.execution_complete":
        turn.open_calls = tuple(call for call in turn.open_calls if call != call_id)
    elif kind == "assistant.turn_end" and (failed or not turn.answered):
        # More model calls follow, or the record that says how the turn ended.
        return []
    elif kind in ("assistant.turn_end", "session.error"):
        post = _end(turn, post)
    elif kind in ("abort", "session.shutdown", "session.resume"):
        # The calls that ran then get no result record. A resume follows a killed CLI, whose
        # stop the runner has reported.
        interrupted = {"error": {"message": "Interrupted."}}
        closed = [
            replace(
                module._tool_event_to_item(
                    "tool.execution_complete",
                    f"{uuid}:{call}",
                    {"toolCallId": call, **interrupted},
                    agent,
                ),
                # The server takes 64 characters, too few for both ids.
                response_id=turn.response_id or f"copilot:{uuid}",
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
    turn.response_id, turn.answered = "", None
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
                records = _records(data)
                start = max((end for end, record in records if record["id"] in seen), default=0)
                turn = _Turn(tail=data[max(0, start - _TAIL_BYTES) : start])
                old = [record for end, record in records if end <= start]
                _follow_all(module, turn, old, {}, agent_name)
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
        new = [record for _, record in _records(fresh, start)]
        post += _follow_all(module, turn, new, mirrored, agent_name)
        post = [action for action in post if action.uuid not in seen]
        turn.tail = (turn.tail + fresh)[-_TAIL_BYTES:]
        # A replaced turn can have the old one's size. Posting it can fail, so *before* wins.
        known[events_file] = {end: turn, offset: before} if post else {offset: before, end: turn}
        return post, end, text

    return read


def wrap_write_state(
    original: Callable[[Path, _ForwardState], bool], module: Any
) -> Callable[[Path, _ForwardState], bool]:
    """Leave a file that holds *state* already: an idle mirror saves at every poll."""

    @functools.wraps(original)
    def write(bridge_dir: Path, state: _ForwardState) -> bool:
        kept = replace(state, seen_uuids=(state.seen_uuids or [])[-module._DEDUP_WINDOW :])
        # A missing file reads as an empty state.
        if (bridge_dir / module._STATE_FILE).exists() and module._read_state(bridge_dir) == kept:
            return True
        return original(bridge_dir, state)

    return write


def wrap_clear_copilot_bridge_state(
    original: Callable[..., None], module: Any
) -> Callable[..., None]:
    """Forget the offset for a relaunch, but not what was posted."""

    @functools.wraps(original)
    def clear(bridge_dir: Path) -> None:
        state = module._read_state(bridge_dir)
        if state.seen_uuids:
            module._write_state(bridge_dir, replace(state, offset=0, last_assistant_text=""))
        else:
            original(bridge_dir)

    return clear


def _add_usage(state: _ForwardState, usage: _UsageRecord) -> None:
    """Count *usage* as posted: the server takes a session's totals, not single calls."""
    state.input_tokens += usage.input_tokens
    state.output_tokens += usage.output_tokens
    state.cache_read_tokens += usage.cache_read_tokens


def _posted_before(module: Any, events_file: Path) -> _ForwardState:
    """Return the position behind what *events_file* holds; the top while there is no file."""
    state = module._ForwardState(seen_uuids=[])
    try:
        records = _records(_read_bytes(events_file, 0))
    except FileNotFoundError:
        return state
    for _, record in records:
        state.seen_uuids.append(record["id"])
        usage = module._event_to_usage(record)
        if usage is not None:
            _add_usage(state, usage)
    return state


def wrap_forward_copilot_events_to_session(
    original: Callable[..., Awaitable[None]], module: Any
) -> Callable[..., Awaitable[None]]:
    """Give a launch without a position one, before Copilot gets its first message.

    Copilot creates the recording with the first message, so one that is there belongs to an
    earlier launch. The state file stays for a restart of the mirror within this launch.
    """

    @functools.wraps(original)
    async def forward(*, bridge_dir: Path, events_file: Path, **rest: Any) -> None:
        import asyncio

        if not (bridge_dir / module._STATE_FILE).exists():
            state = await asyncio.to_thread(_posted_before, module, events_file)
            module._write_state(bridge_dir, state)
        await original(bridge_dir=bridge_dir, events_file=events_file, **rest)

    return forward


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
        "_write_state",
        wrap_write_state,
        "b5461a2ce0e27327",
        "do not rewrite the position file of an idle mirror",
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
register(
    Patch(
        _FORWARDER,
        "forward_copilot_events_to_session",
        wrap_forward_copilot_events_to_session,
        "2ed2741cef957e20",
        "start behind an existing recording when the position was lost with the bridge folder",
    )
)
