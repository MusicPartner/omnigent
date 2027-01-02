"""Native Copilot: every sub-agent shows as a child session.

Copilot writes a sub-agent's records into its parent's ``events.jsonl``, marked with an
``agentId``. Here each sub-agent has its own read position and turn, and the forwarder's own
functions post its records to a session of its own.
"""

from __future__ import annotations

import contextlib
import functools
import hashlib
import json
import logging
import os
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from omnigent._fork.copilot_native_launch import HARNESS, replace_capabilities
from omnigent._fork.copilot_native_state import _add_usage, _follow, _lines, _read_bytes, _Turn
from omnigent._fork.patches import Patch, register

if TYPE_CHECKING:
    import asyncio

    import httpx

    from omnigent.harness_plugins import NativeCodingAgent
    from omnigent.harnesses.copilot_native.forwarder import _ForwardAction, _ForwardState
    from omnigent.runner.subagent_work import _SubagentWorkEntry

_logger = logging.getLogger(__name__)

# The main agent's records after which none of its sub-agents runs any more. A background
# sub-agent that does go on opens its turn again with its next model call.
_STOPS_ALL = ("abort", "session.shutdown", "session.resume")
# Copilot writes a failure as ``session.error`` before ``subagent.failed``.
_ENDS = (*_STOPS_ALL, "subagent.completed", "subagent.failed")
# Stands among a child's posted ids once its session was deleted.
_DELETED = "session deleted"
# Persists a child's minted session id and last reported model beside its forwarder state.
_CHILD_META_FILE = "child_meta.json"
# Stopping a session waits for its forwarder, so the last posts must not take long.
_LAST_POSTS_S = 5.0
# Display-only permission mode for a mirrored Copilot sub-agent row. Never read as a
# permission by any policy, runner, or mode-change path.
SUBAGENT_DISPLAY_MODE_LABEL = "omnigent.copilot_subagent_display_mode"

replace_capabilities(subagents=True)

_live: dict[str, _Subagents] = {}
_mirrored_sessions: set[str] = set()


def _read_child_meta(state_dir: Path) -> tuple[str, str]:
    """Load persisted ``(session_id, reported_model)`` for one child, or ``("", "")``."""
    try:
        data = json.loads((state_dir / _CHILD_META_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "", ""
    if not isinstance(data, dict):
        return "", ""
    session_id = data.get("session_id")
    reported_model = data.get("reported_model")
    return (
        session_id if isinstance(session_id, str) else "",
        reported_model if isinstance(reported_model, str) else "",
    )


def _write_child_meta(state_dir: Path, session_id: str, reported_model: str) -> None:
    """Atomically persist ``(session_id, reported_model)`` for one child."""
    try:
        state_dir.mkdir(parents=True, exist_ok=True)
        tmp = state_dir / (_CHILD_META_FILE + ".tmp")
        tmp.write_text(
            json.dumps({"session_id": session_id, "reported_model": reported_model}),
            encoding="utf-8",
        )
        os.replace(tmp, state_dir / _CHILD_META_FILE)
    except OSError:
        _logger.warning("Could not persist Copilot sub-agent metadata in %s", state_dir)


@dataclass
class _Child:
    """One sub-agent and what its session has been told.

    :param state_dir: Holds the ids of its posted records and its token totals.
    :param posted_up_to: File offset behind its last posted record, or behind the history.
    :param pending: Its records still to follow, and whether to post what they say.
    :param next_try: When a post that the server refused goes again, on the monotonic clock.
    """

    agent_id: str
    state_dir: Path
    state: _ForwardState
    title: str = ""
    session_id: str = ""
    posted_up_to: int = 0
    turn: _Turn = field(default_factory=_Turn)
    pending: deque[tuple[bool, dict[str, Any]]] = field(default_factory=deque)
    next_try: float = 0.0
    observed_model: str = ""
    reported_model: str = ""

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
        *,
        session_id: str,
        bridge_dir: Path,
        agent_name: str,
        events_file: Path,
    ) -> None:
        self.client: httpx.AsyncClient | None = None
        self._module = module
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

    async def collect(self) -> None:
        """Queue what is new; when the CLI is gone, also the end of every turn it left open."""
        import asyncio

        gone, self.cli_gone = self.cli_gone, False
        await asyncio.to_thread(self._collect)
        if gone:
            for child in self._children.values():
                child.pending.append((child.is_shown(), {"type": "abort"}))

    async def poll(self) -> None:
        """Post what is new."""
        import httpx

        stops = self.cli_gone
        await self.collect()
        for child in self._children.values():
            if not stops and time.monotonic() < child.next_try:
                continue
            try:
                await self._deliver(child)
                if (
                    child.session_id
                    and child.observed_model
                    and child.observed_model != child.reported_model
                    and _DELETED not in (child.state.seen_uuids or ())
                ):
                    await self._report_model(child, child.observed_model)
            except (httpx.HTTPError, ValueError):
                if refusals := sum(child.state.refusals.values()):
                    # As the main agent's mirror waits; the other sub-agents go on.
                    wait_s = min(
                        self._module._SUPERVISOR_INITIAL_BACKOFF_S * 2 ** (refusals - 1),
                        self._module._SUPERVISOR_MAX_BACKOFF_S,
                    )
                    child.next_try = time.monotonic() + wait_s
                _logger.warning(
                    "Could not mirror Copilot sub-agent %s; trying again",
                    child.agent_id,
                    exc_info=True,
                )

    def _collect(self) -> None:
        """Queue each new record for the sub-agent it is about."""
        before: dict[str, _Child] = {}
        rows = []
        try:
            cut_at = self._offset - len(self._tail)
            if _read_bytes(self._events_file, cut_at, len(self._tail)) != self._tail:
                # Copilot took a turn out of the file: start again behind what was posted.
                self._offset, self._tail = 0, b""
                before, self._children = self._children, {}
            size = self._events_file.stat().st_size
            history = self._history_up_to(size)
            if not self._offset:
                self._history = min(history, size)
            # The turns that were open, until the record that started them is found again.
            gone = {old.turn.response_id for old in before.values() if old.turn.response_id}
            offset, tail = self._offset, self._tail
            for end, last, record in _lines(self._events_file, offset, tail, sub_agents=True):
                offset, tail = end, last
                if record is None:
                    continue
                gone.discard(f"copilot:{record['id']}")
                agent_id = record.get("agentId")
                child = self._child(agent_id) if isinstance(agent_id, str) and agent_id else None
                if child is not None and record["id"] in (child.state.seen_uuids or ()):
                    child.posted_up_to = max(child.posted_up_to, end)
                # The main agent's other records are not held: they can be most of the file.
                if child is not None or record.get("type") in _STOPS_ALL:
                    rows.append((end, record, child))
        except FileNotFoundError:
            self._history_up_to(0)
            return
        except OSError:
            return
        for end, record, child in rows:
            if child is not None:
                child.pending.append((end > child.posted_up_to, record))
            else:
                for each in self._children.values():
                    each.pending.append((end > each.posted_up_to and each.is_shown(), record))
        for agent_id, old in before.items():
            if old.turn.response_id in gone:
                # The open turn was taken out of the file and leaves no record of its end.
                child = self._child(agent_id)
                child.turn = old.turn
                child.pending.appendleft((True, {"type": "abort"}))
        self._offset, self._tail = offset, tail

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
            session_id, reported_model = _read_child_meta(state_dir)
            self._children[agent_id] = _Child(
                agent_id,
                state_dir,
                self._module._read_state(state_dir),
                session_id=session_id,
                posted_up_to=self._history or 0,
                reported_model=reported_model,
            )
        return self._children[agent_id]

    async def _deliver(self, child: _Child) -> None:
        """Work off the child's queue; a failed post leaves its record in front."""
        while child.pending:
            post, record = child.pending[0]
            following = child.pending[1][1] if len(child.pending) > 1 else {}
            failed = following.get("type") == "session.error"
            turn = replace(child.turn)
            for action in self._actions(child, turn, record, failed):
                seen = child.state.seen_uuids or ()
                if isinstance(action, self._module._UsageRecord) and action.model:
                    child.observed_model = action.model
                if post and action.uuid not in seen and _DELETED not in seen:
                    await self._post(child, action)
                elif not seen and isinstance(action, self._module._UsageRecord):
                    # From the history, whose totals were lost with the bridge folder.
                    _add_usage(child.state, action)
            child.turn = turn
            child.pending.popleft()

    def _actions(
        self, child: _Child, turn: _Turn, record: dict[str, Any], failed: bool
    ) -> list[_ForwardAction]:
        """What *record* means in a session where the sub-agent is the main agent."""
        forwarder, kind = self._module, record.get("type")
        data = record.get("data")
        data = data if isinstance(data, dict) else {}
        record = {**record, "agentId": None}
        if kind == "subagent.started":
            child.title = data.get("agentDisplayName") or data.get("agentName") or ""
            record["type"] = "assistant.turn_start"
        elif kind in _ENDS:
            if not turn.response_id:
                return []
            record = {
                "type": "session.error" if kind == "subagent.failed" else "abort",
                "id": turn.response_id,
                "data": {"message": data.get("error")},
            }
        mirrored = (
            forwarder._event_to_item(record, self._agent_name)
            or forwarder._event_to_terminal(record, child.state.last_assistant_text)
            or forwarder._event_to_compaction(record)
            or forwarder._event_to_usage(record)
        )
        response_id = turn.response_id
        actions = _follow(forwarder, turn, record, failed, mirrored, self._agent_name)
        if response_id and not turn.response_id:
            # One id per turn: what a stop has ended is not ended again by a late record.
            actions[-1] = replace(actions[-1], uuid=f"{response_id}:ended")
        return actions

    async def _post(self, child: _Child, action: _ForwardAction) -> None:
        """Post *action* and remember it; one the server will never accept is put aside."""
        import httpx

        try:
            if not child.session_id:
                child.session_id = await self._start_session(child)
            await self._module._deliver_forward_actions(
                self.client,
                session_id=child.session_id,
                bridge_dir=child.state_dir,
                state=child.state,
                actions=[action],
            )
        except httpx.HTTPStatusError as exc:
            if not self._module._refused_for_good(child.state, action.uuid, exc):
                raise
            if child.session_id and exc.response.status_code != 404:
                await self._module._put_aside(
                    self.client,
                    session_id=child.session_id,
                    bridge_dir=child.state_dir,
                    state=child.state,
                    action=action,
                    exc=exc,
                )
                return
            _logger.warning("Dropped a record of Copilot sub-agent %s: %s", child.agent_id, exc)
            if isinstance(action, self._module._UsageRecord):
                _add_usage(child.state, action)
            child.state.refusals.clear()
            dropped = _DELETED if child.session_id else action.uuid
            child.state.seen_uuids = [*(child.state.seen_uuids or ()), dropped]
            self._module._write_state(child.state_dir, child.state)

    async def _start_session(self, child: _Child) -> str:
        """The child's session id; the server returns the same one for the same sub-agent."""
        import asyncio

        from omnigent._fork.held_posts import HeldClient
        from omnigent.runner.acp_subagent_sessions import _mint_acp_subagent_child

        assert self.client is not None
        minted: asyncio.Future[str] = asyncio.get_running_loop().create_future()
        await _mint_acp_subagent_child(
            cast("httpx.AsyncClient", HeldClient(self.client)),
            parent_id=self._session_id,
            child_key=child.agent_id,
            title=child.title,
            task="",  # The recording holds the prompt as the first message.
            child_id_future=minted,
        )
        child_id = minted.result()
        _mirrored_sessions.add(child_id)
        _write_child_meta(child.state_dir, child_id, child.reported_model)
        return child_id

    async def _report_model(self, child: _Child, model: str) -> None:
        """Report the model the sub-agent actually used so its view displays it."""
        import httpx

        from omnigent._fork.held_posts import HeldClient

        assert self.client is not None
        refusal_key = f"model:{model}"
        try:
            response = await HeldClient(self.client).post(
                f"/v1/sessions/{child.session_id}/events",
                json={"type": "external_model_change", "data": {"model": model}},
            )
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            if 400 <= status < 500 and status not in self._module._RETRIED_STATUSES:
                _logger.warning(
                    "Stopped reporting model %s for Copilot sub-agent %s: HTTP %s",
                    model,
                    child.agent_id,
                    status,
                )
                child.state.refusals.pop(refusal_key, None)
                if status == 404:
                    child.state.seen_uuids = [*(child.state.seen_uuids or ()), _DELETED]
                    self._module._write_state(child.state_dir, child.state)
                child.reported_model = model
                _write_child_meta(child.state_dir, child.session_id, child.reported_model)
                return
            child.state.refusals[refusal_key] = child.state.refusals.get(refusal_key, 0) + 1
            raise
        except httpx.HTTPError:
            child.state.refusals[refusal_key] = child.state.refusals.get(refusal_key, 0) + 1
            raise
        else:
            child.state.refusals.pop(refusal_key, None)
            child.reported_model = model
            _write_child_meta(child.state_dir, child.session_id, child.reported_model)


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
    subagents = _live[session_id] = _Subagents(module, session_id=session_id, **session)
    try:
        while True:
            # An error that got out of here would stop the main agent's forwarder as well.
            try:
                # Before the client opens: the position must be known before the first message.
                await subagents.collect()
                async with open_server_client(
                    base_url, headers=headers, auth=auth, timeout=timeout
                ) as subagents.client:
                    await _poll_until_cancelled(subagents, interval)
            except Exception:
                _logger.exception("Copilot sub-agent forwarder failed; session=%s", session_id)
            await asyncio.sleep(module._SUPERVISOR_INITIAL_BACKOFF_S)
    finally:
        if _live.get(session_id) is subagents:
            del _live[session_id]


async def _poll_until_cancelled(subagents: _Subagents, interval: float) -> None:
    import asyncio

    poll = asyncio.create_task(subagents.poll())
    try:
        while True:
            try:
                await asyncio.shield(poll)
            except Exception:
                _logger.exception("Copilot sub-agent poll failed")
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


def cli_ended(session_id: str) -> None:
    """Tell the forwarder that the CLI's terminal ended by itself; it writes no record then."""
    if (subagents := _live.get(session_id)) is not None:
        subagents.cli_gone = True


def _wrap_subagent_needs_inbox_wake(
    original: Callable[[_SubagentWorkEntry], bool], _module: Any
) -> Callable[[_SubagentWorkEntry], bool]:
    """Copilot gives the result to its main agent itself; a wake would start another turn."""

    @functools.wraps(original)
    def needs_wake(entry: _SubagentWorkEntry) -> bool:
        return entry.child_session_id not in _mirrored_sessions and original(entry)

    return needs_wake


def _wrap_native_agents(
    original: Callable[[], tuple[NativeCodingAgent, ...]], _module: Any
) -> Callable[[], tuple[NativeCodingAgent, ...]]:
    """Name a label for Copilot's sub-agents, which is how a native harness declares them.

    The child sessions themselves carry the vendor-neutral ACP sub-agent label.
    """

    @functools.wraps(original)
    def native_agents() -> tuple[NativeCodingAgent, ...]:
        return tuple(
            replace(agent, subagent_wrapper_label=f"{agent.wrapper_label}-subagent")
            if agent.harness == HARNESS
            else agent
            for agent in original()
        )

    return native_agents


def _display_mode_for_parent(parent_labels: dict[str, str]) -> str | None:
    """Resolve the display-only mode name for a Copilot parent session, or ``None``."""
    from omnigent._fork.copilot_mode_report import shown_mode
    from omnigent._fork.copilot_modes import EXECUTION, EXECUTION_MODES, MODE
    from omnigent._fork.copilot_running_mode import SEEN_MODE

    if seen := parent_labels.get(SEEN_MODE):
        return seen
    if permission := parent_labels.get(MODE):
        return shown_mode(permission, parent_labels.get(EXECUTION) or EXECUTION_MODES[0])
    return None


def _inherit_copilot_child_metadata(
    original: Callable[..., Any], _module: Any
) -> Callable[..., Any]:
    """Copy a Copilot parent's display-only mode and workspace onto a newly minted child.

    Never writes authoritative permission labels (``omnigent.copilot_permission_mode`` etc.),
    so no policy or runner path can treat display metadata as a granted permission, and never
    overwrites labels on an already-existing or adopted child session.
    """

    @functools.wraps(original)
    async def persist(
        parent_id: str,
        parent_conv: Any,
        body: Any,
        conversation_store: Any,
        **options: Any,
    ) -> str:
        import asyncio

        from omnigent._fork.copilot_modes import LABEL
        from omnigent._fork.copilot_started_modes import copilot_form

        parent_labels = parent_conv.labels or {}
        is_copilot_parent = (
            copilot_form(parent_labels.get(LABEL)) is not None
            or parent_labels.get("omnigent.wrapper") == "copilot-native-ui"
        )
        if not is_copilot_parent:
            return cast(
                "str", await original(parent_id, parent_conv, body, conversation_store, **options)
            )

        subagent_id = body.data.get("subagent_id")
        title_raw = body.data.get("title")
        existing_id: str | None = None
        if (
            isinstance(subagent_id, str)
            and subagent_id
            and isinstance(title_raw, str)
            and title_raw
        ):
            title = f"{title_raw}:{subagent_id}"
            existing = await asyncio.to_thread(
                _module._find_acp_subagent_child, conversation_store, parent_id, subagent_id
            )
            if existing is None:
                existing = await asyncio.to_thread(
                    _module._find_subagent_child_by_title,
                    conversation_store,
                    parent_id,
                    title,
                    include_archived=True,
                )
            if existing is not None:
                existing_id = existing.id

        child_id: str = await original(parent_id, parent_conv, body, conversation_store, **options)
        if existing_id == child_id:
            return child_id

        display_mode = _display_mode_for_parent(parent_labels)

        def apply() -> None:
            child = conversation_store.get_conversation(child_id)
            if child is None:
                return
            if display_mode and SUBAGENT_DISPLAY_MODE_LABEL not in child.labels:
                conversation_store.set_labels(
                    child_id, {SUBAGENT_DISPLAY_MODE_LABEL: display_mode}
                )
            if parent_conv.workspace and not child.workspace:
                from sqlalchemy import update

                from omnigent.db.db_models import (
                    SqlConversationMetadata,
                    current_workspace_id,
                )
                from omnigent.stores.conversation_store.sqlalchemy_store import (
                    SqlAlchemyConversationStore,
                )

                if isinstance(conversation_store, SqlAlchemyConversationStore):
                    with conversation_store._session(
                        "inherit_copilot_subagent_workspace"
                    ) as session:
                        session.execute(
                            update(SqlConversationMetadata)
                            .where(
                                SqlConversationMetadata.workspace_id == current_workspace_id(),
                                SqlConversationMetadata.id == child_id,
                                SqlConversationMetadata.workspace.is_(None),
                            )
                            .values(workspace=parent_conv.workspace)
                        )
                        session.commit()

        await asyncio.to_thread(apply)
        return child_id

    return persist


register(
    Patch(
        "omnigent.harness_plugins",
        "native_agents",
        _wrap_native_agents,
        "a5b4126b5804bbef",
        "declare that native Copilot shows its sub-agents",
    )
)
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
        "omnigent.runner.subagent_work",
        "subagent_needs_inbox_wake",
        _wrap_subagent_needs_inbox_wake,
        "de0f3d38e16f94c7",
        "do not announce a sub-agent's result that Copilot has already delivered",
    )
)
register(
    Patch(
        "omnigent.server.routes._sessions.helpers",
        "_persist_external_acp_subagent_start",
        _inherit_copilot_child_metadata,
        "cefcb1df15ee5b9b",
        "inherit Copilot parent permission mode and workspace on mirrored sub-agent children",
        layer=1,
    )
)
