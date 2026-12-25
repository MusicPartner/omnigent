"""Native Copilot: every sub-agent shows as a child session.

Copilot writes a sub-agent's records into its parent's ``events.jsonl``, marked with an
``agentId``. Here each sub-agent has its own read position and turn, and the forwarder's own
functions post its records to a session of its own.
"""

from __future__ import annotations

import contextlib
import functools
import hashlib
import logging
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from omnigent._fork.copilot_native_state import (
    _TAIL_BYTES,
    _follow,
    _read_bytes,
    _records,
    _Turn,
)
from omnigent._fork.patches import Patch, register

if TYPE_CHECKING:
    import asyncio

    import httpx

    from omnigent.harnesses.copilot_native.forwarder import _ForwardAction, _ForwardState
    from omnigent.runner.resource_registry import TerminalExitEvent
    from omnigent.runner.subagent_work import _SubagentWorkEntry

_logger = logging.getLogger(__name__)

# The main agent's records after which none of its sub-agents runs any more. A background
# sub-agent that does go on opens its turn again with its next model call.
_STOPS_ALL = ("abort", "session.shutdown", "session.resume")
_ENDS = (*_STOPS_ALL, "subagent.completed")
# Stopping a session waits for its forwarder, so the last posts must not take long.
_LAST_POSTS_S = 5.0

_live: dict[str, _Subagents] = {}
_mirrored_sessions: set[str] = set()


@dataclass
class _Child:
    """One sub-agent and what its session has been told.

    :param state_dir: Holds the ids of its posted records and its token totals.
    :param posted_up_to: File offset behind its last posted record, or behind the history.
    :param pending: Its records still to follow, and whether to post what they say.
    """

    agent_id: str
    state_dir: Path
    state: _ForwardState
    title: str = ""
    session_id: str = ""
    posted_up_to: int = 0
    turn: _Turn = field(default_factory=_Turn)
    pending: deque[tuple[bool, dict[str, Any]]] = field(default_factory=deque)

    def is_shown(self) -> bool:
        """Whether this launch or an earlier one has something to show for it.

        A stop must not open a session for a sub-agent known only from the history.
        """
        return bool(self.state.seen_uuids) or any(post for post, _ in self.pending)


class _Subagents:
    """Follows the sub-agents in one session's ``events.jsonl``."""

    def __init__(
        self,
        module: Any,
        client: httpx.AsyncClient,
        *,
        session_id: str,
        bridge_dir: Path,
        agent_name: str,
        events_file: Path,
    ) -> None:
        self._module = module
        self._client = client
        self._session_id = session_id
        self._bridge_dir = bridge_dir
        self._agent_name = agent_name
        self._events_file = events_file
        self._offset = 0
        self._tail = b""
        self._children: dict[str, _Child] = {}
        self._history: int | None = None
        # A launch follows a CLI that is gone, and that CLI may have left turns open.
        self.cli_gone = True

    async def poll(self) -> None:
        """Post what is new; when the CLI is gone, also end every turn it left open."""
        import asyncio

        import httpx

        gone, self.cli_gone = self.cli_gone, False
        await asyncio.to_thread(self._collect)
        for child in self._children.values():
            if gone:
                child.pending.append((child.is_shown(), {"type": "abort"}))
            try:
                await self._deliver(child)
            except (httpx.HTTPError, ValueError):
                _logger.warning(
                    "Could not mirror Copilot sub-agent %s; trying again",
                    child.agent_id,
                    exc_info=True,
                )

    def _collect(self) -> None:
        """Queue each new record for the sub-agent it is about."""
        try:
            data = _read_bytes(self._events_file, self._offset - len(self._tail))
            if not data.startswith(self._tail):
                # Copilot took a turn out of the file: start again behind what was posted.
                self._offset, self._tail = 0, b""
                self._children.clear()
                data = _read_bytes(self._events_file, 0)
        except FileNotFoundError:
            self._history_up_to(0)
            return
        except OSError:
            return
        history = self._history_up_to(len(data))
        if not self._offset:
            self._history = min(history, len(data))
        new = data[len(self._tail) : data.rfind(b"\n") + 1]
        rows = []
        for end, record in _records(new, self._offset):
            agent_id = record.get("agentId")
            child = self._child(agent_id) if isinstance(agent_id, str) and agent_id else None
            if child is not None and record["id"] in (child.state.seen_uuids or ()):
                child.posted_up_to = max(child.posted_up_to, end)
            rows.append((end, record, child))
        for end, record, child in rows:
            if child is not None:
                child.pending.append((end > child.posted_up_to, record))
            elif record.get("type") in _STOPS_ALL:
                for each in self._children.values():
                    each.pending.append((end > each.posted_up_to and each.is_shown(), record))
        self._offset += len(new)
        self._tail = (self._tail + new)[-_TAIL_BYTES:]

    def _history_up_to(self, size: int) -> int:
        """Where the records to post begin: at *size* when no launch has saved a place yet.

        A recording that exists before the first poll was shown by an earlier launch whose
        bridge folder is gone, or belongs to the session this one was forked from.
        """
        if self._history is None:
            folder = self._bridge_dir / "subagents"
            state = self._module._read_state(folder)
            if not (folder / self._module._STATE_FILE).exists():
                state = replace(state, offset=size)
                self._module._write_state(folder, state)
            self._history = state.offset
        return self._history

    def _child(self, agent_id: str) -> _Child:
        if agent_id not in self._children:
            folder = hashlib.sha256(agent_id.encode()).hexdigest()[:16]
            state_dir = self._bridge_dir / "subagents" / folder
            self._children[agent_id] = _Child(
                agent_id,
                state_dir,
                self._module._read_state(state_dir),
                posted_up_to=self._history or 0,
            )
        return self._children[agent_id]

    async def _deliver(self, child: _Child) -> None:
        """Work off the child's queue; a failed post leaves its record in front."""
        while child.pending:
            post, record = child.pending[0]
            turn = replace(child.turn)
            for action in self._actions(child, turn, record):
                if post and action.uuid not in (child.state.seen_uuids or ()):
                    await self._post(child, action)
            child.turn = turn
            child.pending.popleft()

    def _actions(self, child: _Child, turn: _Turn, record: dict[str, Any]) -> list[_ForwardAction]:
        """What *record* means in a session where the sub-agent is the main agent."""
        forwarder, kind = self._module, record.get("type")
        data = record.get("data")
        data = data if isinstance(data, dict) else {}
        record = {**record, "agentId": None}
        if kind == "subagent.started":
            child.title = data.get("agentDisplayName") or data.get("agentName") or ""
            record["type"] = "assistant.turn_start"
        elif kind == "subagent.failed":
            # Also after a turn that looked answered: a failed model call can be an empty answer.
            record |= {"type": "session.error", "data": {"message": data.get("error")}}
        elif kind in _ENDS:
            if not turn.response_id:
                return []
            record = {"type": "abort", "id": turn.response_id}
        mirrored = (
            forwarder._event_to_item(record, self._agent_name)
            or forwarder._event_to_terminal(record, child.state.last_assistant_text)
            or forwarder._event_to_compaction(record)
            or forwarder._event_to_usage(record)
        )
        response_id, answered = turn.response_id, turn.answered
        actions = _follow(forwarder, turn, record, mirrored, self._agent_name)
        if kind == "session.task_complete":
            turn.answered = True
        elif kind == "assistant.message" and data.get("chunkIndex"):
            # A later part of one answer; an earlier part may have asked for a tool.
            turn.answered = turn.answered and answered
        if response_id and not turn.response_id:
            # One id per turn: what a stop has ended is not ended again by a late record.
            actions[-1] = replace(actions[-1], uuid=f"{response_id}:ended")
        return actions

    async def _post(self, child: _Child, action: _ForwardAction) -> None:
        """Post *action* and remember it; one the server will never accept is dropped."""
        import httpx

        from omnigent.harnesses.devin_native.forwarder import _post_failure_is_permanent

        try:
            if not child.session_id:
                child.session_id = await self._start_session(child)
            await self._module._deliver_forward_actions(
                self._client,
                session_id=child.session_id,
                bridge_dir=child.state_dir,
                state=child.state,
                actions=[action],
            )
        except httpx.HTTPStatusError as exc:
            if not _post_failure_is_permanent(exc):
                raise
            _logger.warning("Dropped a record of Copilot sub-agent %s: %s", child.agent_id, exc)

    async def _start_session(self, child: _Child) -> str:
        """The child's session id; the server returns the same one for the same sub-agent."""
        import asyncio

        from omnigent.runner.acp_subagent_sessions import _mint_acp_subagent_child

        minted: asyncio.Future[str] = asyncio.get_running_loop().create_future()
        await _mint_acp_subagent_child(
            self._client,
            parent_id=self._session_id,
            child_key=child.agent_id,
            title=child.title,
            task="",  # The recording holds the prompt as the first message.
            child_id_future=minted,
        )
        _mirrored_sessions.add(minted.result())
        return minted.result()


async def _forward_subagents(
    module: Any,
    *,
    base_url: str,
    headers: dict[str, str],
    session_id: str,
    auth: httpx.Auth | None = None,
    poll_interval_s: float | None = None,
    **session: Any,
) -> None:
    """Mirror the session's sub-agents until cancelled; then end those still running."""
    import asyncio

    import httpx

    from omnigent.cli_auth import open_server_client

    interval = module._DEFAULT_POLL_INTERVAL_S if poll_interval_s is None else poll_interval_s
    timeout = httpx.Timeout(module._POST_TIMEOUT_S)
    async with open_server_client(base_url, headers=headers, auth=auth, timeout=timeout) as client:
        subagents = _live[session_id] = _Subagents(
            module, client, session_id=session_id, **session
        )
        poll = asyncio.create_task(subagents.poll())
        try:
            while True:
                try:
                    await asyncio.shield(poll)
                except Exception:
                    _logger.exception("Copilot sub-agent poll failed; session=%s", session_id)
                await asyncio.sleep(interval)
                poll = asyncio.create_task(subagents.poll())
        except asyncio.CancelledError:
            with contextlib.suppress(Exception):
                async with asyncio.timeout(_LAST_POSTS_S):
                    # A post under way is finished: cut off, it would be sent again.
                    await poll
                    subagents.cli_gone = True
                    await subagents.poll()
            raise
        finally:
            if _live.get(session_id) is subagents:
                del _live[session_id]


def wrap_supervise_copilot_forwarder(
    original: Callable[..., Any], module: Any
) -> Callable[..., Any]:
    """Run the sub-agents' forwarder beside the main agent's."""

    @functools.wraps(original)
    async def supervise(**options: Any) -> None:
        import asyncio

        # A group also waits for the last posts of a forwarder that is being cancelled.
        async with asyncio.TaskGroup() as forwarders:
            forwarders.create_task(original(**options))
            forwarders.create_task(_forward_subagents(module, **options))

    return supervise


def _wrap_set_terminal_exit_publisher(
    original: Callable[..., None], _module: Any
) -> Callable[..., None]:
    """Tell the forwarder when the CLI's terminal ends by itself; it writes no record then."""

    @functools.wraps(original)
    def set_publisher(self: Any, publisher: Callable[[TerminalExitEvent], None]) -> None:
        def publish(event: TerminalExitEvent) -> None:
            subagents = _live.get(event.session_id)
            if subagents is not None and event.terminal_name == "copilot":
                subagents.cli_gone = True
            publisher(event)

        original(self, publish)

    return set_publisher


def _wrap_subagent_needs_inbox_wake(
    original: Callable[[_SubagentWorkEntry], bool], _module: Any
) -> Callable[[_SubagentWorkEntry], bool]:
    """Copilot gives the result to its main agent itself; a wake would start another turn."""

    @functools.wraps(original)
    def needs_wake(entry: _SubagentWorkEntry) -> bool:
        return entry.child_session_id not in _mirrored_sessions and original(entry)

    return needs_wake


register(
    Patch(
        "omnigent.harnesses.copilot_native.forwarder",
        "supervise_copilot_forwarder",
        wrap_supervise_copilot_forwarder,
        "9cc18ad3f86fb6aa",
        "show each Copilot sub-agent as a child session",
    )
)
register(
    Patch(
        "omnigent.runner.resource_registry",
        "SessionResourceRegistry.set_terminal_exit_publisher",
        _wrap_set_terminal_exit_publisher,
        "19b408f9bd5cde67",
        "end the sub-agents of a Copilot CLI that died without a record",
    )
)
register(
    Patch(
        "omnigent.runner.subagent_work",
        "subagent_needs_inbox_wake",
        _wrap_subagent_needs_inbox_wake,
        "de0f3d38e16f94c7",
        "do not announce a sub-agent's result that Copilot has already delivered",
    )
)
