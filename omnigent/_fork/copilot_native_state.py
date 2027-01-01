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
import logging
import secrets
import time
from collections import deque
from collections.abc import Awaitable, Callable, Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from omnigent._fork.patches import Patch, register

if TYPE_CHECKING:
    from omnigent.harnesses.copilot_native.forwarder import (
        _ForwardAction,
        _ForwardState,
        _UsageRecord,
    )

_logger = logging.getLogger(__name__)
_FORWARDER = "omnigent.harnesses.copilot_native.forwarder"
# A record ends with its id, timestamp and parent id, so this much tells two records apart.
_TAIL_BYTES = 256
_RELOAD_ERROR = "plugin reload failed"
_READ_AGAIN_S = (2.0, 5.0, 10.0)


@dataclass
class _Turn:
    """The main agent's turn after the records read so far.

    :param response_id: Names the open turn on all its status edges; ``""`` between turns.
    :param answered: Whether this model call answered, so its ``turn_end`` is final; ``None``
        before its first message.
    :param said: Whether the person's last message got text back.
    :param open_calls: Tool calls without a result record, each mapped to its call's response id.
    :param tail: The last bytes read, to notice that the file was cut.
    """

    response_id: str = ""
    answered: bool | None = None
    said: bool = False
    open_calls: tuple[tuple[str, str], ...] = ()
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


def _lines(
    events_file: Path,
    start: int = 0,
    tail: bytes = b"",
    stop: int | None = None,
    *,
    sub_agents: bool = False,
) -> Iterator[tuple[int, bytes, dict[str, Any] | None]]:
    """Read the complete lines behind *start* one at a time; a recording can be huge.

    Each comes with the offset behind it, the last bytes up to there and its record, or
    ``None``.

    :param tail: The last bytes before *start*.
    :param stop: Read no line that ends behind this offset.
    """
    with open(events_file, "rb") as log:
        log.seek(start)
        for line in log:
            end = start + len(line)
            if not line.endswith(b"\n") or (stop is not None and end > stop):
                return
            records = _records(line, start, sub_agents=sub_agents)
            start, tail = end, (tail + line[-_TAIL_BYTES:])[-_TAIL_BYTES:]
            yield end, tail, records[0][1] if records else None


def _follow_all(
    module: Any,
    turn: _Turn,
    lines: Iterable[tuple[int, bytes, dict[str, Any] | None]],
    mirrored: Mapping[str, _ForwardAction],
    agent: str,
) -> list[_ForwardAction]:
    """Move *turn* past *lines* and return what to post for their records.

    :param mirrored: What upstream maps a record to, by record id.
    """

    def records() -> Iterator[dict[str, Any]]:
        for _, turn.tail, record in lines:
            if record is not None:
                yield record

    post: list[_ForwardAction] = []
    found = records()
    record = next(found, None)
    while record is not None:
        following = next(found, None)
        failed = (
            following is not None
            and following.get("type") == "session.error"
            and not _goes_on(following)
        )
        post += _follow(module, turn, record, failed, mirrored.get(record["id"]), agent)
        record = following
    return post


def _goes_on(error: dict[str, Any]) -> bool:
    """Whether Copilot trusts the folder and only could not load its plugins again.

    That happens when another Copilot changes them just then, and no turn has failed. The other
    errors of the trust question are real: the message was not sent.
    """
    data = error.get("data")
    if not isinstance(data, dict) or data.get("errorType") != "folder_trust":
        return False
    return _RELOAD_ERROR in str(data.get("message")).lower()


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
        if not turn.response_id or turn.response_id in _given_up:
            turn.response_id = f"copilot:{uuid}"
            post = [module._TerminalStatus(uuid, "running", None, turn.response_id)]
    # Only a person's message has no source; autopilot's own continuation names one.
    elif kind == "user.message" and not data.get("source"):
        turn.said = False
    elif kind == "assistant.message":
        turn.said = turn.said or bool(data.get("content"))
        # One answer can come as several messages, and any of them can ask for a tool.
        turn.answered = turn.answered is not False and not data.get("toolRequests")
        thought = data.get("reasoningText")
        if isinstance(thought, str) and thought.strip():
            item = module._MirrorItem(
                uuid=f"{uuid}:reasoning",
                item_type="reasoning",
                item_data={
                    "agent": agent,
                    "summary": [],
                    "content": [{"type": "reasoning_text", "text": thought}],
                },
                response_id=f"copilot:{uuid}",
            )
            post = [item, *post]
    elif kind == "session.usage_checkpoint":
        # What the session has cost, written when Copilot stops: 1 AI credit is 1e9 and $0.01.
        nano = data.get("totalNanoAiu")
        if isinstance(nano, (int, float)) and nano > 0:
            usage = module._UsageRecord(uuid, 0, 0, 0, 0, None)
            usage.cost_usd = nano / 1e11
            post = [usage]
    elif kind == "session.task_complete":
        # Autopilot answers with a tool call and writes no message after it.
        turn.answered = True
        summary = data.get("summary")
        if not turn.said and isinstance(summary, str) and summary.strip():
            turn.said = True
            item = module._MirrorItem(
                uuid=uuid,
                item_type="message",
                item_data={
                    "role": "assistant",
                    "agent": agent,
                    "content": [{"type": "output_text", "text": summary.strip()}],
                },
                response_id=turn.response_id or f"copilot:{uuid}",
            )
            post = [item]
    elif kind == "tool.execution_start" and isinstance(call_id, str):
        call_response = (
            mirrored.response_id if isinstance(mirrored, module._MirrorItem) else f"copilot:{uuid}"
        )
        turn.open_calls += ((call_id, call_response),)
    elif kind == "tool.execution_complete":
        call_response = next(
            (rid for call, rid in turn.open_calls if call == call_id),
            None,
        )
        turn.open_calls = tuple((call, rid) for call, rid in turn.open_calls if call != call_id)
        if call_response is not None and post and isinstance(post[0], module._MirrorItem):
            post = [replace(post[0], response_id=call_response)]
    elif kind == "assistant.turn_end" and (failed or not turn.answered):
        # More model calls follow, or the record that says how the turn ended.
        return []
    elif kind == "session.error" and _goes_on(record):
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
                # Pair with the call's response id (also fits the server's 64-char cap).
                response_id=call_response or turn.response_id or f"copilot:{uuid}",
            )
            for call, call_response in turn.open_calls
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


# Goes in front of a web message that Copilot would not send to its model; see the pane module.
PLAIN_TEXT_MARK = "\u200b"


def _without_mark(action: _ForwardAction) -> _ForwardAction:
    """Give a message back as it was sent, because the server finds it by its text."""
    data = getattr(action, "item_data", {})
    if data.get("role") == "user":
        for part in data["content"]:
            part["text"] = part["text"].removeprefix(PLAIN_TEXT_MARK).lstrip()
    return action


# By recording, the turn a running mirror read last; empty when it has ended.
_open_turns: dict[Path, str] = {}
# By recording, when it last held the end of a turn; and the turns that ended without one.
_ends: dict[Path, float] = {}
_given_up: set[str] = set()
_MIRROR_CATCHES_UP_S = 1.0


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
                start, tail, turn = 0, b"", _Turn()
                for end, last, record in _lines(events_file):
                    if record is not None and record["id"] in seen:
                        start, tail = end, last
                _follow_all(module, turn, _lines(events_file, stop=start), {}, agent_name)
                if turn.tail != tail:
                    # The file was cut between the two passes: the next poll reads it again.
                    return [], offset, last_assistant_text
                if before is not None and before.response_id not in ("", turn.response_id):
                    # The open turn was withdrawn and leaves no record of its end.
                    uuid = f"{before.response_id}:withdrawn"
                    post.append(module._TerminalStatus(uuid, "idle", None, before.response_id))
            actions, end, text = original(
                events_file, start, seen, agent_name, last_assistant_text
            )
            mirrored = {action.uuid: _without_mark(action) for action in actions}
            new = _lines(events_file, start, turn.tail, end)
            post += _follow_all(module, turn, new, mirrored, agent_name)
        except OSError:
            return [], offset, last_assistant_text
        post = [action for action in post if action.uuid not in seen]
        # A replaced turn can have the old one's size. Posting it can fail, so *before* wins.
        known[events_file] = {end: turn, offset: before} if post else {offset: before, end: turn}
        if any(isinstance(a, module._TerminalStatus) and a.status != "running" for a in post):
            _ends[events_file] = time.monotonic()
        _open_turns[events_file] = "" if turn.response_id in _given_up else turn.response_id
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


async def _imported_ids(
    module: Any, session_id: str, connection: Mapping[str, Any], events_file: Path
) -> set[str]:
    """The records behind the last items of an imported chat; empty for every other chat.

    The person may have gone on in Copilot between the import and the first start here.
    """
    import asyncio

    import httpx

    from omnigent._fork.copilot_import import is_import_of
    from omnigent._fork.held_posts import server_client

    if not is_import_of(session_id, events_file.parent.name):
        return set()
    # The position is found once, so a server that restarts just now gets some time.
    for pause in (*_READ_AGAIN_S, None):
        try:
            async with server_client(module, connection) as client:
                response = await client.get(
                    f"/v1/sessions/{session_id}/items", params={"limit": 100, "order": "desc"}
                )
                response.raise_for_status()
                items = response.json()["data"]
        except (httpx.HTTPError, ValueError, KeyError):
            _logger.warning("Could not read what was imported into %s", session_id, exc_info=True)
            if pause is not None:
                await asyncio.sleep(pause)
        else:
            return {str(item.get("response_id")).removeprefix("copilot:") for item in items}
    # Showing nothing twice is the safe side: the chat starts behind the whole recording.
    return set()


def _posted_before(
    module: Any, events_file: Path, imported: Collection[str] = ()
) -> _ForwardState:
    """Return the position behind what *events_file* holds; the top while there is no file.

    :param imported: Records that the chat got by an import; the last of them that is in the
        file is the position then, so that the chat gets what Copilot wrote after it.
    """
    state = module._ForwardState(seen_uuids=[])
    # The state file keeps no more ids than this.
    posted: deque[str] = deque(maxlen=module._DEDUP_WINDOW)
    try:
        # What Copilot adds from now on is new, not posted.
        stop = events_file.stat().st_size
        if imported:
            ends = (
                end
                for end, _, record in _lines(events_file, stop=stop)
                if record is not None and record["id"] in imported
            )
            stop = max(ends, default=stop)
        for _, _, record in _lines(events_file, stop=stop):
            if record is None:
                continue
            posted.append(record["id"])
            usage = module._event_to_usage(record)
            if usage is not None:
                _add_usage(state, usage)
    except FileNotFoundError:
        return state
    state.seen_uuids = list(posted)
    return state


async def _tell_the_end(
    module: Any, connection: Mapping[str, Any], events_file: Path, message: str
) -> None:
    """Show in the chat why Copilot was ended, and fail the turn that was open.

    :param connection: What the mirror was started with.
    """
    import asyncio

    from omnigent._fork.held_posts import server_client

    # The mirror first posts what Copilot wrote last.
    await asyncio.sleep(_MIRROR_CATCHES_UP_S)
    turn = _open_turns.get(events_file)
    # The web shows one card for an item and a status that have all of this in common.
    item = module._MirrorItem(
        uuid=secrets.token_hex(16),
        item_type="error",
        item_data={"source": "execution", "code": "native_turn_error", "message": message},
        response_id=turn or f"copilot:{secrets.token_hex(16)}",
    )
    async with server_client(module, connection) as client:
        await module._post_conversation_item(
            client, session_id=connection["session_id"], item=item
        )
        if turn:
            await module._post_external_session_status(
                client,
                session_id=connection["session_id"],
                terminal=module._TerminalStatus(item.uuid, "failed", message, turn),
            )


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

        from omnigent._fork.copilot_native_clear import continue_elsewhere
        from omnigent._fork.copilot_native_hook_watch import keep_policies
        from omnigent._fork.copilot_native_status import followed
        from omnigent._fork.copilot_native_todos import report_todos
        from omnigent._fork.copilot_running_mode import report_terminal
        from omnigent._fork.copilot_shells import report_terminal_shells

        # Before the server is asked, which can take longer than the first message here.
        state = None
        if not (bridge_dir / module._STATE_FILE).exists():
            state = await asyncio.to_thread(_posted_before, module, events_file)
        tell = functools.partial(_tell_the_end, module, rest, events_file)
        watch = asyncio.create_task(keep_policies(bridge_dir, events_file.parent, tell))
        report = asyncio.create_task(report_terminal(module, rest, bridge_dir, events_file))
        shells = asyncio.create_task(report_terminal_shells(rest, events_file))
        todos = asyncio.create_task(report_todos(module, rest, events_file))
        try:
            if state is not None:
                if ids := await _imported_ids(module, rest["session_id"], rest, events_file):
                    state = await asyncio.to_thread(_posted_before, module, events_file, ids)
                module._write_state(bridge_dir, state)
            async with followed(module, rest, bridge_dir, events_file) as session:
                move = asyncio.create_task(continue_elsewhere(module, rest, session, tell))
                try:
                    await original(bridge_dir=bridge_dir, events_file=events_file, **rest)
                finally:
                    move.cancel()
        finally:
            watch.cancel()
            report.cancel()
            shells.cancel()
            todos.cancel()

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
        "05138f7581cb26e9",
        "start behind an existing recording when the position was lost with the bridge folder",
    )
)
