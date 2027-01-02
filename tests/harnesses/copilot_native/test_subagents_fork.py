"""Native Copilot sub-agents as child sessions, over a recording of the real CLI.

``subagents.jsonl`` holds one sub-agent the main agent waits for and one in the background.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import shutil
from collections import defaultdict
from collections.abc import Callable, Iterator
from itertools import count
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest

from omnigent import cli_auth, harness_plugins
from omnigent._fork import copilot_native_subagents as subagents
from omnigent._fork import copilot_running_mode, held_posts
from omnigent.harnesses.copilot_native import forwarder
from omnigent.runner import subagent_work
from omnigent.runner.resource_registry import SessionResourceRegistry
from omnigent.util.http_retry import RateLimitGate
from tests._helpers.polling import poll_until_async
from tests.harnesses.copilot_native.test_state_fork import (
    _recording,
    _server_refuses,
    _summary,
)

_ONE = "0e7de2e1-4e58-4590-ac80-341afd9cff7c"
_TWO = "21ebbaf5-2e3f-42b4-9a38-062eb4d830b7"
_ONE_TURN = "copilot:18d88424-b510-403d-97a0-ec5e963d7eb9"
_TWO_TURN = "copilot:3bef5c11-be34-4499-b0f5-d98110467539"
_POSTS = {
    _ONE: [
        ("running", _ONE_TURN),
        ("user", "SUBTASK-PROMPT-XYZ do it"),
        ("usage", "10"),
        ("call", "call_sub1"),
        ("output", "call_sub1", "sub-shell\n<shellId: 1 completed with exit code 0>"),
        ("usage", "20"),
        ("assistant", "Unteragent Ergebnis äöü SUBMARK"),
        ("idle", _ONE_TURN),
    ],
    _TWO: [
        ("running", _TWO_TURN),
        ("user", "SUBTASK-PROMPT-BGB do it"),
        ("usage", "10"),
        ("call", "call_sub2"),
        ("output", "call_sub2", "sub-shell2\n<shellId: 2 completed with exit code 0>"),
        ("usage", "20"),
        ("assistant", "Hintergrund Ergebnis"),
        ("idle", _TWO_TURN),
    ],
}
_RECORDS = _recording("subagents")
# The first sub-agent's shell call has started and has no result yet.
_IN_TOOL_CALL = _RECORDS[: 1 + next(i for i, r in enumerate(_RECORDS) if b"echo sub-shell" in r)]
_STOPPED = [*_POSTS[_ONE][:4], ("output", "call_sub1", "Interrupted."), ("idle", _ONE_TURN)]


def _record(kind: str, uuid: str, agent_id: str = "", **data: Any) -> bytes:
    record = {"type": kind, "data": data, "id": uuid}
    if agent_id:
        record["agentId"] = agent_id
    return json.dumps(record).encode() + b"\n"


class _Session:
    """A main session with its forwarder, its recording and a server that accepts events."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.events_file = tmp_path / "events.jsonl"
        self.bridge_dir = tmp_path / "bridge"
        self.started: list[dict[str, Any]] = []
        self.models: dict[str, list[str]] = defaultdict(list)
        self.posted: dict[str, list[tuple[str, ...]]] = defaultdict(list)
        self.posted_before_stop: dict[str, list[tuple[str, ...]]] = {}
        self.refuse: Callable[[str], int] = lambda session_id: 0
        self.supervise = forwarder.supervise_copilot_forwarder

        def answer(request: httpx.Request) -> httpx.Response:
            session_id = request.url.path.split("/")[3]
            if status := self.refuse(session_id):
                return httpx.Response(status)
            event = json.loads(request.content)
            if _server_refuses(event):
                return httpx.Response(400)
            if event["type"] == "external_acp_subagent_start":
                self.started.append(event["data"])
                child_id = event["data"]["subagent_id"]
                return httpx.Response(202, json={"child_session_id": child_id})
            if event["type"] == "external_model_change":
                self.models[session_id].append(event["data"]["model"])
                return httpx.Response(202, json={})
            self.posted[session_id].append(_summary(event))
            return httpx.Response(202, json={})

        monkeypatch.setattr(forwarder, "_SUPERVISOR_INITIAL_BACKOFF_S", 0.02)
        # The mode reporter has a client of its own (test_fork_copilot_native_report.py).
        monkeypatch.setattr(copilot_running_mode, "report_terminal", AsyncMock())
        monkeypatch.setattr(
            "omnigent.cli_auth.open_server_client",
            lambda base_url, **_: httpx.AsyncClient(
                base_url=base_url, transport=httpx.MockTransport(answer)
            ),
        )

    def launch(
        self,
        *contents: list[bytes],
        then: Callable[[], None] = lambda: None,
        until: Callable[[], bool] = lambda: True,
    ) -> dict[str, list[tuple[str, ...]]]:
        """Launch the terminal, let the file take each content, do *then*, and stop it.

        :param until: What to wait for before the stop, which itself ends every sub-agent.
        """
        forwarder.clear_copilot_bridge_state(self.bridge_dir)
        asyncio.run(self._run(contents, then, until))
        return self.posted

    async def _run(
        self,
        contents: tuple[list[bytes], ...],
        then: Callable[[], None],
        until: Callable[[], bool],
    ) -> None:
        subagents._live.pop("conv_1", None)
        task = asyncio.create_task(
            self.supervise(
                base_url="http://server",
                headers={},
                session_id="conv_1",
                bridge_dir=self.bridge_dir,
                agent_name="copilot",
                events_file=self.events_file,
                poll_interval_s=0.001,
            )
        )
        # Copilot writes its first record seconds after the first poll.
        await poll_until_async(self._has_polled, interval_s=0.002)
        for content in contents:
            self._write(content)
            await poll_until_async(self._has_read_all, interval_s=0.002)
        then()
        await poll_until_async(until, interval_s=0.002)
        self.posted_before_stop = {name: list(posts) for name, posts in self.posted.items()}
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    def _write(self, content: list[bytes]) -> None:
        """Append to the file or cut it, as Copilot does."""
        new = b"".join(content)
        with open(self.events_file, "ab") as log:
            log.write(new[log.tell() :])
        os.truncate(self.events_file, len(new))

    def _has_polled(self) -> bool:
        """Whether each forwarder has a position, so that what comes now is new to it."""
        if not (self.bridge_dir / forwarder._STATE_FILE).exists():
            return False
        if not hasattr(self.supervise, "__wrapped__"):
            return True
        live = subagents._live.get("conv_1")
        return live is not None and live._history is not None and not live.cli_gone

    def _has_read_all(self) -> bool:
        size = self.events_file.stat().st_size
        if forwarder._read_state(self.bridge_dir).offset != size:
            return False
        live = subagents._live.get("conv_1")
        return live is None or (
            live._offset == size and not any(child.pending for child in live._children.values())
        )


@pytest.fixture
def session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Session:
    return _Session(tmp_path, monkeypatch)


@pytest.mark.parametrize("record_by_record", [False, True])
def test_each_sub_agent_gets_one_session_with_all_its_items(
    session: _Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, record_by_record: bool
) -> None:
    contents = (
        [_RECORDS[: count + 1] for count in range(len(_RECORDS))]
        if record_by_record
        else [_RECORDS]
    )
    alone = tmp_path / "alone"
    alone.mkdir()
    main_only = _Session(alone, monkeypatch)
    main_only.supervise = forwarder.supervise_copilot_forwarder.__wrapped__  # type: ignore[attr-defined]
    main_posts = main_only.launch(*contents)["conv_1"]

    session = _Session(tmp_path, monkeypatch)
    assert session.launch(*contents) == {"conv_1": main_posts, **_POSTS}
    assert session.posted_before_stop == session.posted
    assert [(start["subagent_id"], start["title"]) for start in session.started] == [
        (_ONE, "worker-one"),
        (_TWO, "worker-two"),
    ]


def test_two_sub_agents_at_once_stay_apart(session: _Session) -> None:
    one = [record for record in _RECORDS if _ONE.encode() in record]
    two = [record for record in _RECORDS if f'"agentId": "{_TWO}"'.encode() in record]
    mixed = [record for pair in zip(one, two, strict=False) for record in pair]
    mixed += [*one[len(two) :], *two[len(one) :]]

    assert session.launch(*[mixed[: count + 1] for count in range(len(mixed))]) == _POSTS


@pytest.mark.parametrize("cut", range(5, len(_RECORDS), 3))
def test_a_restart_continues_without_loss_or_repeat(session: _Session, cut: int) -> None:
    session.launch(_RECORDS[:cut])
    posted = session.launch(_RECORDS[:cut], _RECORDS)

    for agent_id, expected in _POSTS.items():
        # The restart ends the open turn and its tool call; the rest comes once, in order.
        items = [
            post
            for post in posted[agent_id]
            if post[0] not in ("running", "idle") and post[-1] != "Interrupted."
        ]
        assert items == expected[1:-1]
        assert posted[agent_id][-1][0] == "idle"

    before = {name: list(posts) for name, posts in posted.items()}
    assert session.launch(_RECORDS) == before


def test_a_withdrawn_turn_repeats_nothing(session: _Session) -> None:
    withdrawn = _record("user.message", "withdrawn", content="x" * 400)
    posted = session.launch(_IN_TOOL_CALL, [*_IN_TOOL_CALL, withdrawn], _IN_TOOL_CALL, _RECORDS)

    assert {agent_id: posted[agent_id] for agent_id in _POSTS} == _POSTS


def _server_down(session: _Session) -> None:
    session.refuse = lambda session_id: 503


def _terminal_died(session: _Session) -> None:
    registry = SimpleNamespace()
    exits: list[object] = []
    SessionResourceRegistry.set_terminal_exit_publisher(registry, exits.append)  # type: ignore[arg-type]
    for name in ("shell", "copilot"):
        event = SimpleNamespace(session_id="conv_1", terminal_name=name, exit_status=None)
        registry._terminal_exit_publisher(event)
        assert exits[-1] is event
        assert subagents._live["conv_1"].cli_gone is (name == "copilot")


@pytest.mark.parametrize("how", ["stop", "terminal died", "interrupt", "kill of the runner too"])
def test_no_sub_agent_keeps_running_without_its_cli(session: _Session, how: str) -> None:
    contents = [_IN_TOOL_CALL]
    if how == "interrupt":
        contents.append([*_IN_TOOL_CALL, _record("abort", "abort-1", reason="user_initiated")])
    then = {"terminal died": _terminal_died, "kill of the runner too": _server_down}.get(how)
    ends_before_the_stop = how in ("interrupt", "terminal died")
    posted = session.launch(
        *contents,
        then=lambda: then and then(session),
        until=lambda: not ends_before_the_stop or session.posted[_ONE] == _STOPPED,
    )
    if how == "kill of the runner too":
        assert posted[_ONE] == _POSTS[_ONE][:4]
        session.refuse = lambda session_id: 0
        session.launch(*contents)

    assert posted[_ONE] == _STOPPED
    resumed = [*contents[-1], _record("session.resume", "resume-1")]
    assert session.launch(contents[-1], resumed)[_ONE] == _STOPPED


@pytest.mark.parametrize("cut", [len(_IN_TOOL_CALL), len(_RECORDS)])
def test_an_existing_recording_without_a_saved_position_is_history(
    session: _Session, cut: int
) -> None:
    usage = {"model": "gpt-4.1", "inputTokens": 10, "outputTokens": 5}
    session.launch(_RECORDS[:cut])
    before = {name: list(posts) for name, posts in session.posted.items()}
    started = list(session.started)
    shutil.rmtree(session.bridge_dir)
    resumed = [*_RECORDS[:cut], _record("session.resume", "resume-1")]
    follow_up = [
        _record("assistant.turn_start", "t-2", _ONE),
        _record("session.usage_record", "s-2", _ONE, usage=usage),
        _record("assistant.message", "m-2", _ONE, content="done", toolRequests=[]),
        _record("assistant.turn_end", "e-2", _ONE),
    ]

    session.launch(_RECORDS[:cut], resumed)
    session.launch(resumed)
    assert session.started == started
    assert session.posted[_ONE] == before[_ONE]

    # Only what is new is posted, also after the next launch, and the token totals go on.
    tokens = max(int(post[1]) for post in before[_ONE] if post[0] == "usage")
    session.launch([*resumed, *follow_up])
    assert session.launch([*resumed, *follow_up])[_ONE] == [
        *before[_ONE],
        ("running", "copilot:t-2"),
        ("usage", str(tokens + 10)),
        ("assistant", "done"),
        ("idle", "copilot:t-2"),
    ]


@pytest.mark.parametrize(
    ("record_by_record", "states"),
    [(False, ["running", "failed"]), (True, ["running", "idle", "failed"])],
)
def test_a_failed_model_call_is_reported_once(
    session: _Session, record_by_record: bool, states: list[str]
) -> None:
    """Copilot writes an empty answer and the end of its turn before the error."""
    records = [
        _record("assistant.turn_start", "t-1", _ONE),
        _record("assistant.message", "m-1", _ONE, content="", toolRequests=[]),
        _record("assistant.turn_end", "e-1", _ONE),
        _record("session.error", "x-1", _ONE, message="no quota"),
        _record("subagent.failed", "f-1", _ONE, error="no quota"),
    ]
    contents = [records[: at + 1] for at in range(len(records))] if record_by_record else [records]

    assert [state for state, _ in session.launch(*contents)[_ONE]] == states
    assert session.posted_before_stop == session.posted


def test_a_sub_agent_whose_open_turn_left_the_file_ends(session: _Session) -> None:
    before_it_started = _RECORDS[:4]
    session.launch(_IN_TOOL_CALL, before_it_started)
    assert session.posted_before_stop[_ONE] == _STOPPED

    # Only its second turn is taken out: the file still holds the first one.
    follow_up = _record("assistant.turn_start", "t-2", _TWO)
    session.launch(_RECORDS, [*_RECORDS, follow_up], _RECORDS)
    assert session.posted_before_stop[_TWO] == [
        *_POSTS[_TWO],
        ("running", "copilot:t-2"),
        ("idle", "copilot:t-2"),
    ]


def test_a_deleted_child_session_is_not_created_again(session: _Session) -> None:
    session.launch(_IN_TOOL_CALL)
    more = [*_IN_TOOL_CALL, _record("user.message", "u-2", _ONE, content="more")]
    session.refuse = lambda session_id: 404 if session_id == _ONE else 0
    session.launch(_IN_TOOL_CALL, more)
    started, posted = list(session.started), list(session.posted[_ONE])

    session.refuse = lambda session_id: 0
    session.launch(more, [*more, _record("user.message", "u-3", _ONE, content="and more")])

    assert (session.started, session.posted[_ONE]) == (started, posted)


def test_the_main_mirror_survives_a_failing_sub_agent_client(
    session: _Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(forwarder, "_SUPERVISOR_INITIAL_BACKOFF_S", 0.001)
    working, opened = cli_auth.open_server_client, count()

    def fails_the_second_time(*args: Any, **options: Any) -> Any:
        if next(opened) == 1:
            raise OSError("no certificate store")
        return working(*args, **options)

    monkeypatch.setattr(cli_auth, "open_server_client", fails_the_second_time)
    posted = session.launch(_RECORDS)

    assert next(opened) == 3
    assert posted["conv_1"] and {name: posted[name] for name in _POSTS} == _POSTS


@pytest.mark.parametrize(
    ("kind", "data", "end"),
    [
        ("subagent.failed", {"error": "no quota"}, ("failed", _ONE_TURN)),
        ("subagent.completed", {"cancelled": True}, ("idle", _ONE_TURN)),
    ],
)
def test_a_sub_agent_that_does_not_finish_ends_once(
    session: _Session, kind: str, data: dict[str, Any], end: tuple[str, str]
) -> None:
    started = _RECORDS[: 1 + next(i for i, r in enumerate(_RECORDS) if b"subagent.started" in r)]

    posted = session.launch([*started, _record(kind, "end-1", _ONE, **data)])

    assert posted[_ONE] == [("running", _ONE_TURN), end]
    assert session.posted_before_stop == session.posted


def test_a_follow_up_message_runs_the_sub_agent_again(session: _Session) -> None:
    follow_up = [
        _record("user.message", "u-2", _TWO, content="more"),
        _record("assistant.turn_start", "t-2", _TWO),
        _record("assistant.message", "m-2", _TWO, content="done", toolRequests=[]),
        _record("assistant.turn_end", "e-2", _TWO),
    ]

    assert session.launch(_RECORDS, [*_RECORDS, *follow_up])[_TWO] == [
        *_POSTS[_TWO],
        ("user", "more"),
        ("running", "copilot:t-2"),
        ("assistant", "done"),
        ("idle", "copilot:t-2"),
    ]
    assert session.posted_before_stop == session.posted


def test_sub_agent_reports_model_from_usage(session: _Session) -> None:
    """Each native Copilot sub-agent reports its actual model once per model."""
    session.launch(_RECORDS)

    assert session.models[_ONE] == ["gpt-4.1"]
    assert session.models[_TWO] == ["gpt-4.1"]


def test_sub_agent_retries_model_report_after_failure_and_restart(
    session: _Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed model-change post is retried even after usage was persisted and restarted."""
    block_model = True
    original_open = cli_auth.open_server_client

    def wrap_client(base_url: str, **kwargs: Any) -> httpx.AsyncClient:
        inner = original_open(base_url, **kwargs)
        transport = inner._transport

        class _Gate(httpx.AsyncBaseTransport):
            async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
                if (
                    block_model
                    and json.loads(request.content).get("type") == "external_model_change"
                ):
                    return httpx.Response(503)
                return await transport.handle_async_request(request)

        return httpx.AsyncClient(base_url=base_url, transport=_Gate())

    monkeypatch.setattr(cli_auth, "open_server_client", wrap_client)
    session.launch(_RECORDS)
    assert session.models[_ONE] == []

    # After restart, usage records are already in seen_uuids, yet the model is still reported
    # using the persisted child_id without re-minting external_acp_subagent_start.
    starts_before_restart = len(session.started)
    block_model = False
    session.launch(_RECORDS)
    assert len(session.started) == starts_before_restart
    assert session.models[_ONE] == ["gpt-4.1"]
    assert session.models[_TWO] == ["gpt-4.1"]


def test_restart_with_unchanged_history_does_not_recreate_deleted_child(
    session: _Session,
) -> None:
    """Recheck 1: restarting with unchanged history never re-mints a deleted child."""
    session.launch(_RECORDS)
    starts_after_first = len(session.started)
    assert starts_after_first == 2

    # Simulate deleting the child session on the server, then restarting with unchanged history.
    session.refuse = lambda session_id: 404 if session_id in (_ONE, _TWO) else 0
    session.launch(_RECORDS)
    assert len(session.started) == starts_after_first


def test_permanent_404_on_model_report_stops_retrying(
    session: _Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Recheck 2: permanent 4xx on external_model_change stops retrying across idle polls."""
    model_attempts: dict[str, int] = defaultdict(int)
    original_open = cli_auth.open_server_client

    def wrap_client(base_url: str, **kwargs: Any) -> httpx.AsyncClient:
        inner = original_open(base_url, **kwargs)
        transport = inner._transport

        class _Gate(httpx.AsyncBaseTransport):
            async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
                body = json.loads(request.content)
                if body.get("type") == "external_model_change":
                    child_id = request.url.path.split("/")[3]
                    model_attempts[child_id] += 1
                    return httpx.Response(404)
                return await transport.handle_async_request(request)

        return httpx.AsyncClient(base_url=base_url, transport=_Gate())

    monkeypatch.setattr(cli_auth, "open_server_client", wrap_client)

    async def run_with_idle_polls() -> None:
        subagents._live.pop("conv_1", None)
        task = asyncio.create_task(
            session.supervise(
                base_url="http://server",
                headers={},
                session_id="conv_1",
                bridge_dir=session.bridge_dir,
                agent_name="copilot",
                events_file=session.events_file,
                poll_interval_s=0.005,
            )
        )
        await poll_until_async(session._has_polled, interval_s=0.002)
        session._write(_RECORDS)
        await poll_until_async(session._has_read_all, interval_s=0.002)
        # Let several idle polls pass.
        await asyncio.sleep(0.05)
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    asyncio.run(run_with_idle_polls())
    assert model_attempts == {_ONE: 1, _TWO: 1}


def test_copilot_child_display_mode_grants_no_permission_when_parent_becomes_manual(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Display-only mode never overrides policy checks when parent switches to Manual."""
    from omnigent._fork import copilot_manual_tools
    from omnigent.server.routes._sessions import helpers
    from omnigent.server.schemas import SessionEventInput
    from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore

    store = SqlAlchemyConversationStore(f"sqlite:///{(tmp_path / 'test.db').as_posix()}")
    monkeypatch.setattr("omnigent.runtime.get_conversation_store", lambda: store)
    monkeypatch.setattr(
        "omnigent.runtime.get_agent_store", lambda: SimpleNamespace(get=lambda _id: None)
    )
    parent = store.create_conversation(
        kind="default",
        title="parent",
        agent_id="a" * 32,
        runner_id="runner_1",
        workspace=str(tmp_path / "repo"),
    )
    store.set_labels(
        parent.id,
        {
            "omnigent.wrapper": "copilot-native-ui",
            "omnigent.unattended_harness": "copilot-native",
            "omnigent.copilot_permission_mode": "assisted",
            "omnigent.copilot_execution_mode": "agent",
            "omnigent.copilot_terminal_mode": "assisted",
            "omnigent.copilot_terminal_permission": "assisted",
        },
    )
    parent = store.get_conversation(parent.id)
    assert parent is not None

    body = SessionEventInput(
        type="external_acp_subagent_start",
        data={"subagent_id": "sub_1", "title": "worker", "description": "check"},
    )
    child_id = asyncio.run(
        helpers._persist_external_acp_subagent_start(parent.id, parent, body, store)
    )
    child = store.get_conversation(child_id)
    assert child is not None
    assert child.workspace == parent.workspace
    assert child.labels[subagents.SUBAGENT_DISPLAY_MODE_LABEL] == "assisted"
    # No authoritative permission labels are copied onto the child.
    for key in (
        "omnigent.unattended_harness",
        "omnigent.copilot_permission_mode",
        "omnigent.copilot_execution_mode",
        "omnigent.copilot_terminal_mode",
        "omnigent.copilot_terminal_permission",
        "omnigent.wrapper",
    ):
        assert key not in child.labels

    # When the parent switches to Manual, the child must be treated as Manual too.
    store.set_labels(parent.id, {"omnigent.copilot_permission_mode": "manual"})
    assert copilot_manual_tools._is_manual(child) is True


def test_copilot_child_duplicate_title_adoption_preserves_existing_labels(tmp_path: Path) -> None:
    """Finding 2: adopting an existing child never overwrites its authoritative labels."""
    from omnigent.server.routes._sessions import helpers
    from omnigent.server.schemas import SessionEventInput
    from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore

    store = SqlAlchemyConversationStore(f"sqlite:///{(tmp_path / 'test.db').as_posix()}")
    parent = store.create_conversation(
        kind="default",
        title="parent",
        agent_id="a" * 32,
        runner_id="runner_1",
        workspace=str(tmp_path / "repo"),
    )
    store.set_labels(
        parent.id,
        {
            "omnigent.wrapper": "copilot-native-ui",
            "omnigent.unattended_harness": "copilot-native",
            "omnigent.copilot_permission_mode": "allow-all",
            "omnigent.copilot_execution_mode": "agent",
            "omnigent.copilot_terminal_mode": "allow-all",
        },
    )
    existing = store.create_conversation(
        kind="sub_agent",
        title="worker:sub_1",
        parent_conversation_id=parent.id,
        agent_id=parent.agent_id,
        runner_id=parent.runner_id,
        sub_agent_name="worker",
    )
    store.set_labels(
        existing.id,
        {
            "omnigent.unattended_harness": "copilot-native",
            "omnigent.copilot_permission_mode": "manual",
            "omnigent.copilot_execution_mode": "agent",
        },
    )
    parent = store.get_conversation(parent.id)
    assert parent is not None

    body = SessionEventInput(
        type="external_acp_subagent_start",
        data={"subagent_id": "sub_1", "title": "worker", "description": "check"},
    )
    adopted_id = asyncio.run(
        helpers._persist_external_acp_subagent_start(parent.id, parent, body, store)
    )
    assert adopted_id == existing.id
    adopted = store.get_conversation(adopted_id)
    assert adopted is not None
    assert adopted.labels["omnigent.copilot_permission_mode"] == "manual"
    assert subagents.SUBAGENT_DISPLAY_MODE_LABEL not in adopted.labels


def test_refused_posts_are_sent_again_and_hold_up_no_other_sub_agent(
    session: _Session, request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(forwarder, "_SUPERVISOR_INITIAL_BACKOFF_S", 0.02)
    # Every refusal logs a traceback, and pytest takes half a second to format one.
    request.addfinalizer(lambda: logging.disable(logging.NOTSET))
    logging.disable(logging.CRITICAL)
    attempts: dict[str, Iterator[int]] = defaultdict(count)
    # The first child was deleted; for the others every second post meets a busy server.
    session.refuse = lambda session_id: (
        404 if session_id == _ONE else 503 if next(attempts[session_id]) % 2 == 0 else 0
    )

    posted = session.launch(_RECORDS)

    assert posted[_ONE] == []
    assert posted[_TWO] == _POSTS[_TWO]


def test_a_refused_cost_report_of_a_sub_agent_still_counts(
    session: _Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    others = _server_refuses

    def refuses(event: dict[str, Any]) -> bool:
        return others(event) or event["data"].get("cumulative_input_tokens") == 10

    monkeypatch.setitem(globals(), "_server_refuses", refuses)

    posted = session.launch(_RECORDS)

    assert [post for post in posted[_ONE] if post[0] == "usage"] == [("usage", "20")]


def test_only_a_mirrored_result_wakes_nobody(session: _Session) -> None:
    session.launch(_RECORDS)

    def needs_wake(child_id: str) -> bool:
        entry = SimpleNamespace(child_session_id=child_id, wrapper_label=None)
        return subagent_work.subagent_needs_inbox_wake(entry)  # type: ignore[arg-type]

    assert [needs_wake(child_id) for child_id in (_ONE, "conv_dispatched")] == [False, True]


def test_the_harness_declares_its_sub_agents() -> None:
    assert harness_plugins.harness_capabilities()["copilot-native"].subagents
    (agent,) = [row for row in harness_plugins.native_agents() if row.harness == "copilot-native"]
    assert agent.subagent_wrapper_label == "copilot-native-ui-subagent"


def test_a_rate_limit_loses_no_record_of_a_sub_agent(
    session: _Session, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(held_posts, "_gate", RateLimitGate(base_s=0.001))
    answers = {"conv_1": [429, 429], _ONE: [0, 429], _TWO: [429]}
    session.refuse = lambda session_id: (answers[session_id] or [0]).pop(0)
    with caplog.at_level(logging.WARNING, subagents.__name__):
        posted = session.launch(_RECORDS)
    assert {agent_id: posted[agent_id] for agent_id in _POSTS} == _POSTS
    assert [record for record in caplog.records if record.name == subagents.__name__] == []
