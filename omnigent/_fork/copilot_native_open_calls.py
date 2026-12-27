"""Which tool calls of native Copilot are open, and the pause that lets a message in between.

Copilot asks questions only inside a call, between its first hook and its end. A question can
come seconds after the last hook, when one answer of the model holds several calls, and an MCP
server can ask without any hook. So "no call is open" is the only sign that none can come.

The relay in the runner writes the calls; the sender of a message, in another process, reads them.
Each side writes its own file before it reads the other's, so one of them always sees the other.
"""

from __future__ import annotations

import contextlib
import json
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from omnigent._fork.copilot_native_state import _read_bytes, _records
from omnigent.windows_file_locks import wrap_retry_on_sharing_violation, write_json_with_retry

_CALLS_FILE = "open-calls.json"
#: The sender renews these while they hold, so one that died stops nothing for long.
MESSAGE_WAITS = "message-waits"
LIST_IS_OPEN = "queue-list-open"
#: An approval's key is on its way; whoever sends it ends this, so no hold runs out before.
KEY_GOES_IN = "approval-key-goes-in"
_RENEWED_S = 3.0
_ENDS = ("postToolUse", "postToolUseFailure")
_ASKED = "permissionRequest"
# The longest a hook's answer is held: while the list is open, and behind the last open call.
_LONGEST_HOLD_S = 10.0
_BETWEEN_CALLS_S = 5.0
_POLL_S = 0.05
# These run a command that is already approved, for minutes, and ask nothing more meanwhile.
_COMMAND_TOOLS = frozenset({"powershell", "bash"})
# A question was on the screen 0.05 to 0.43 s after the hook's answer, and the hook for a
# question came up to 1.6 s after the first one.
_DRAWN_S = 1.5
_NO_REQUEST_S = 5.0
_LOG_TAIL = 1_000_000

_writing = threading.Lock()


@dataclass(frozen=True)
class _Call:
    """An open call: the last hook that was answered for it, and when; 0.0 for not yet."""

    tool: str
    event: str
    answered_at: float


def no_calls_yet(bridge_dir: Path) -> None:
    """Begin a launch. Without this file nobody knows, and every message waits for the turn."""
    write_json_with_retry(bridge_dir / _CALLS_FILE, {})


def _read(bridge_dir: Path) -> dict[str, _Call] | None:
    read_text = wrap_retry_on_sharing_violation((bridge_dir / _CALLS_FILE).read_text)
    try:
        calls = json.loads(read_text(encoding="utf-8"))
        return {call_id: _Call(**call) for call_id, call in calls.items()}
    except (OSError, ValueError, TypeError, AttributeError):
        return None


def last_change(bridge_dir: Path) -> float:
    """Return when a call was last recorded, 0.0 for never."""
    try:
        return (bridge_dir / _CALLS_FILE).stat().st_mtime
    except OSError:
        return 0.0


def _open_calls(bridge_dir: Path) -> dict[str, _Call] | None:
    """Return the open calls, ``None`` when that is unknown."""
    calls = _read(bridge_dir)
    if not calls:
        return calls
    # Refused and stopped calls end without a hook, but Copilot records their end.
    ended, stopped_at = _ends_in_the_recording(bridge_dir)
    return {
        call_id: call
        for call_id, call in calls.items()
        if call_id not in ended and not 0 < call.answered_at < stopped_at
    }


def _ends_in_the_recording(bridge_dir: Path) -> tuple[set[str], float]:
    from omnigent._fork.copilot_native_turns import _read_launch, _size

    ended: set[str] = set()
    agent_of: dict[str, object] = {}
    stopped_at = 0.0
    with contextlib.suppress(OSError, ValueError, TypeError):
        if launch := _read_launch(bridge_dir):
            start = max(0, _size(launch.events_file) - _LOG_TAIL)
            data = _read_bytes(Path(launch.events_file), start)
            for _, record in _records(data, sub_agents=True):
                agent = record.get("agentId")
                if record.get("type") == "tool.execution_start":
                    agent_of[str(record["data"].get("toolCallId"))] = agent
                elif record.get("type") == "tool.execution_complete":
                    ended.add(str(record["data"].get("toolCallId")))
                elif record.get("type") == "abort" and agent:
                    # Only this sub-agent stops, and the others work on.
                    ended.update(call for call, its in agent_of.items() if its == agent)
                elif record.get("type") == "abort":
                    ended.update(agent_of)
                    stopped_at = datetime.fromisoformat(record["timestamp"]).timestamp()
    return ended, stopped_at


def no_question_can_come(bridge_dir: Path, composer_for_s: float) -> bool:
    """Return whether a key for the composer cannot meet a question.

    :param composer_for_s: How long the composer has been on the screen without a break.
    """
    calls = _open_calls(bridge_dir)
    if not calls:
        return calls is not None
    call, *others = calls.values()
    if others or call.tool not in _COMMAND_TOOLS or not call.answered_at:
        return False
    drawn_s = _DRAWN_S if call.event == _ASKED else _NO_REQUEST_S
    # Behind another call of the same answer, its question opens only when that one has ended.
    quiet_s = time.time() - max(call.answered_at, last_change(bridge_dir))
    return min(quiet_s, composer_for_s) > drawn_s and not _a_model_decides(bridge_dir)


def _a_model_decides(bridge_dir: Path) -> bool:
    """Whether Copilot lets a model judge each command, and may ask long after the hook."""
    from omnigent._fork.copilot_native_modes import log_records
    from omnigent._fork.copilot_native_turns import _read_launch

    if launch := _read_launch(bridge_dir):
        for record in log_records(Path(launch.events_file), 0, "session.permissions_changed"):
            return bool(record["data"].get("allowAllPermissionMode") == "auto")
    return False


@contextlib.contextmanager
def announced(bridge_dir: Path, name: str) -> Iterator[Callable[[], None]]:
    """Announce *name* to the relay, and yield what renews it."""
    path = bridge_dir / name

    def renew() -> None:
        path.write_bytes(b"")

    try:
        renew()
        yield renew
    finally:
        with contextlib.suppress(OSError):
            path.unlink(missing_ok=True)


def _is_announced(bridge_dir: Path, name: str) -> bool:
    try:
        return abs(time.time() - (bridge_dir / name).stat().st_mtime) < _RENEWED_S
    except OSError:
        return False


@contextlib.contextmanager
def answering(
    bridge_dir: Path, event: str, body: Mapping[str, Any], answer: Mapping[str, Any]
) -> Iterator[None]:
    """Record the call that a hook's *answer* is for, and hold it while a message goes in."""
    refused = "deny" in (answer.get("permissionDecision"), answer.get("behavior"))
    ended = refused or event in _ENDS
    _record(bridge_dir, event, body, ended, answered_at=0.0)
    began = time.monotonic()
    while _must_wait(bridge_dir, ended, time.monotonic() - began):
        time.sleep(_POLL_S)
    if not ended:
        _record(bridge_dir, event, body, ended, answered_at=time.time())
    yield


def _must_wait(bridge_dir: Path, ended: bool, waited_s: float) -> bool:
    if _is_announced(bridge_dir, KEY_GOES_IN):
        return True
    if _is_announced(bridge_dir, LIST_IS_OPEN):
        return waited_s < _LONGEST_HOLD_S
    # Behind the last call the model goes on at once, and would not see the message.
    return (
        ended
        and waited_s < _BETWEEN_CALLS_S
        and _is_announced(bridge_dir, MESSAGE_WAITS)
        and _open_calls(bridge_dir) == {}
    )


def _record(
    bridge_dir: Path, event: str, body: Mapping[str, Any], ended: bool, *, answered_at: float
) -> None:
    tool, call_id = str(body.get("toolName")), body.get("toolCallId")
    with _writing:
        # Without the stopped ones: a long log no longer shows their end later.
        calls = _open_calls(bridge_dir)
        if calls is None:
            return
        # Copilot leaves the id out of its request for permission.
        ids = [call_id] if call_id else [key for key, call in calls.items() if call.tool == tool]
        if ended and len(ids) == 1:
            calls.pop(ids[0], None)
        elif not ended:
            calls.update(dict.fromkeys(ids, _Call(tool, event, answered_at)))
        write_json_with_retry(
            bridge_dir / _CALLS_FILE, {key: asdict(call) for key, call in calls.items()}
        )
