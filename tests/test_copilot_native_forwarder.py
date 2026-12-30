"""Unit tests for the copilot-native events.jsonl → session forwarder.

Covers the pure mapping layer (:func:`_event_to_item`, :func:`_event_to_terminal`,
:func:`_event_to_compaction`) and the durable-offset reader
(:func:`_read_new_forward_events`) against event shapes captured from a real
``copilot`` v1.0.122 ``session-state/<id>/events.jsonl``.
"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest

from omnigent._fork import copilot_running_mode, held_posts
from omnigent.harnesses.copilot_native.forwarder import (
    _CompactionStatus,
    _deliver_forward_actions,
    _ForwardState,
    _MirrorItem,
    _read_new_forward_events,
    _read_state,
    _TerminalStatus,
    _UsageRecord,
    _write_state,
    clear_copilot_bridge_state,
    forward_copilot_events_to_session,
)
from omnigent.util import http_retry
from tests._helpers.polling import poll_until_async


def _event(event_type: str, data: dict, event_id: str) -> dict:
    return {"type": event_type, "data": data, "id": event_id, "timestamp": "t", "parentId": None}


def _write_lines(path: Path, events: list[dict]) -> None:
    path.write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")


def test_user_message_mirrored(tmp_path: Path) -> None:
    events_file = tmp_path / "events.jsonl"
    _write_lines(
        events_file,
        [_event("user.message", {"content": "fix the bug"}, "u1")],
    )
    actions, offset, _ = _read_new_forward_events(events_file, 0, set(), "copilot-native-ui", "")
    assert len(actions) == 1
    item = actions[0]
    assert isinstance(item, _MirrorItem)
    assert item.item_data["role"] == "user"
    assert item.item_data["content"] == [{"type": "input_text", "text": "fix the bug"}]
    assert item.response_id == "copilot:u1"
    assert offset == events_file.stat().st_size


def test_memory_and_system_sourced_user_rows_skipped(tmp_path: Path) -> None:
    events_file = tmp_path / "events.jsonl"
    _write_lines(
        events_file,
        [
            _event(
                "user.message",
                {
                    "content": "",
                    "transformedContent": "<memories>x</memories>",
                    "source": "memory",
                },
                "m1",
            ),
            _event("user.message", {"content": "real"}, "u1"),
        ],
    )
    actions, _, _ = _read_new_forward_events(events_file, 0, set(), "a", "")
    assert [a.uuid for a in actions] == ["u1"]


def test_assistant_message_mirrored_tool_only_skipped(tmp_path: Path) -> None:
    events_file = tmp_path / "events.jsonl"
    _write_lines(
        events_file,
        [
            _event(
                "assistant.message",
                {"messageId": "m1", "content": "On it.\n", "toolRequests": []},
                "a1",
            ),
            _event(
                "assistant.message",
                {"messageId": "m2", "content": "", "toolRequests": [{"name": "bash"}]},
                "a2",
            ),
        ],
    )
    actions, _, last = _read_new_forward_events(events_file, 0, set(), "copilot-native-ui", "")
    assert len(actions) == 1
    item = actions[0]
    assert item.item_data["role"] == "assistant"
    assert item.item_data["agent"] == "copilot-native-ui"
    assert item.item_data["content"][0]["text"] == "On it."
    assert last == "On it."


def test_attachment_marker_stripped_from_mirrored_text(tmp_path: Path) -> None:
    events_file = tmp_path / "events.jsonl"
    _write_lines(
        events_file,
        [_event("user.message", {"content": "[Attached: /tmp/x.png]\ndo the thing"}, "u1")],
    )
    actions, _, _ = _read_new_forward_events(events_file, 0, set(), "a", "")
    assert actions[0].item_data["content"][0]["text"] == "do the thing"


def test_turn_end_posts_idle_with_last_assistant_text(tmp_path: Path) -> None:
    events_file = tmp_path / "events.jsonl"
    _write_lines(
        events_file,
        [
            _event("assistant.message", {"content": "done."}, "a1"),
            _event("assistant.turn_end", {"turnId": "0"}, "t1"),
        ],
    )
    actions, _, last = _read_new_forward_events(events_file, 0, set(), "a", "")
    terminal = actions[-1]
    assert isinstance(terminal, _TerminalStatus)
    assert terminal.status == "idle"
    assert terminal.output == "done."
    assert last == ""


def test_shutdown_is_terminal(tmp_path: Path) -> None:
    events_file = tmp_path / "events.jsonl"
    _write_lines(events_file, [_event("session.shutdown", {"shutdownType": "routine"}, "s1")])
    actions, _, _ = _read_new_forward_events(events_file, 0, set(), "a", "")
    assert isinstance(actions[0], _TerminalStatus) and actions[0].status == "idle"


def test_tool_calls_mirrored_as_function_items(tmp_path: Path) -> None:
    events_file = tmp_path / "events.jsonl"
    subagent_tool = _event("tool.execution_start", {"toolCallId": "c9", "toolName": "view"}, "t9")
    subagent_tool["agentId"] = "sub-1"
    _write_lines(
        events_file,
        [
            _event("assistant.message", {"content": "Checking."}, "a1"),
            _event(
                "tool.execution_start",
                {"toolCallId": "c1", "toolName": "bash", "arguments": {"command": "ls"}},
                "t1",
            ),
            _event(
                "tool.execution_complete",
                {"toolCallId": "c1", "success": True, "result": {"content": "README.md"}},
                "t2",
            ),
            _event(
                "tool.execution_complete",
                {"toolCallId": "c2", "success": False, "error": {"message": "denied"}},
                "t3",
            ),
            subagent_tool,
            _event("assistant.turn_end", {"turnId": "0"}, "e1"),
        ],
    )
    actions, _, _ = _read_new_forward_events(events_file, 0, set(), "agent", "")
    items = [action for action in actions if isinstance(action, _MirrorItem)]
    assert [(item.item_type, item.item_data) for item in items[1:]] == [
        (
            "function_call",
            {"agent": "agent", "name": "bash", "arguments": '{"command": "ls"}', "call_id": "c1"},
        ),
        ("function_call_output", {"call_id": "c1", "output": "README.md"}),
        ("function_call_output", {"call_id": "c2", "output": "denied"}),
    ]
    terminal = actions[-1]
    assert isinstance(terminal, _TerminalStatus) and terminal.output == "Checking."


def test_subagent_message_and_turn_end_ignored(tmp_path: Path) -> None:
    events_file = tmp_path / "events.jsonl"
    events = [
        _event("assistant.message", {"content": "sub-agent notes"}, "a1"),
        _event("assistant.turn_end", {"turnId": "0"}, "t1"),
    ]
    for event in events:
        event["agentId"] = "sub-1"
    _write_lines(events_file, events)
    actions, _, _ = _read_new_forward_events(events_file, 0, set(), "a", "")
    assert actions == []


def _usage_event(event_id: str, usage: dict, agent_id: str | None = None) -> dict:
    event = _event("session.usage_record", {"apiCallIdFromUsageId": "x", "usage": usage}, event_id)
    if agent_id:
        event["agentId"] = agent_id
    return event


class _RecordingClient:
    def __init__(self) -> None:
        self.posts: list[dict] = []

    async def post(self, url: str, json: dict) -> object:
        self.posts.append(json)

        class _Response:
            status_code = 200
            headers: dict = {}

            def raise_for_status(self) -> None:
                return None

        return _Response()


async def test_usage_records_post_running_totals_and_context(tmp_path: Path) -> None:
    events_file = tmp_path / "events.jsonl"
    first = {
        "model": "claude-sonnet-5.5",
        "inputTokens": 27000,
        "outputTokens": 50,
        "cacheReadTokens": 20000,
        "maxPromptTokens": 200000,
    }
    second = {"model": "claude-sonnet-5.5", "inputTokens": 28000, "outputTokens": 600}
    _write_lines(
        events_file,
        [
            _usage_event("u1", first),
            _usage_event("u2", {"model": "m", "inputTokens": 999}, agent_id="sub-1"),
            _usage_event("u3", second),
        ],
    )
    actions, _, _ = _read_new_forward_events(events_file, 0, set(), "a", "")
    assert [action.uuid for action in actions if isinstance(action, _UsageRecord)] == ["u1", "u3"]

    client = _RecordingClient()
    state = _ForwardState(offset=0, seen_uuids=[])
    await _deliver_forward_actions(
        client, session_id="s", bridge_dir=tmp_path, state=state, actions=actions
    )
    assert [post["data"] for post in client.posts] == [
        {
            "cumulative_input_tokens": 27000,
            "cumulative_output_tokens": 50,
            "cumulative_cache_read_input_tokens": 20000,
            "context_tokens": 27050,
            "context_window": 200000,
            "model": "claude-sonnet-5.5",
        },
        {
            "cumulative_input_tokens": 55000,
            "cumulative_output_tokens": 650,
            "cumulative_cache_read_input_tokens": 20000,
            "context_tokens": 28600,
            "model": "claude-sonnet-5.5",
        },
    ]
    # Totals survive a restart through the persisted state.
    restored = _read_state(tmp_path)
    assert (restored.input_tokens, restored.output_tokens, restored.cache_read_tokens) == (
        55000,
        650,
        20000,
    )


def test_session_error_posts_failed_with_message(tmp_path: Path) -> None:
    events_file = tmp_path / "events.jsonl"
    quota = {
        "errorType": "quota",
        "statusCode": 402,
        "message": "You have exceeded your monthly quota",
    }
    _write_lines(
        events_file,
        [
            _event("user.message", {"content": "reply with OK"}, "u1"),
            _event("session.error", quota, "e1"),
            _event("session.error", {"errorType": "rate_limit"}, "e2"),
        ],
    )
    actions, _, _ = _read_new_forward_events(events_file, 0, set(), "a", "")
    failed = [action for action in actions if isinstance(action, _TerminalStatus)]
    assert [(action.status, action.output) for action in failed] == [
        ("failed", "You have exceeded your monthly quota"),
        ("failed", "GitHub Copilot reported a rate_limit error."),
    ]


def test_subagent_session_error_ignored(tmp_path: Path) -> None:
    events_file = tmp_path / "events.jsonl"
    error = _event("session.error", {"errorType": "model", "message": "boom"}, "e1")
    error["agentId"] = "sub-1"
    _write_lines(events_file, [error])
    actions, _, _ = _read_new_forward_events(events_file, 0, set(), "a", "")
    assert actions == []


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        ({"compactionAttemptId": "c"}, "in_progress"),
        ({"success": True, "outcome": "applied"}, "completed"),
        ({"success": False}, "failed"),
    ],
)
def test_compaction_events(tmp_path: Path, data: dict, expected: str) -> None:
    etype = (
        "session.compaction_start" if expected == "in_progress" else "session.compaction_complete"
    )
    events_file = tmp_path / "events.jsonl"
    _write_lines(events_file, [_event(etype, data, "c1")])
    actions, _, _ = _read_new_forward_events(events_file, 0, set(), "a", "")
    assert isinstance(actions[0], _CompactionStatus) and actions[0].status == expected


def test_unrelated_events_ignored(tmp_path: Path) -> None:
    events_file = tmp_path / "events.jsonl"
    _write_lines(
        events_file,
        [
            _event("session.start", {"sessionId": "s"}, "e1"),
            _event("hook.start", {}, "e2"),
            _event("tool.execution_start", {"toolName": "bash"}, "e3"),
            _event("session.usage_record", {}, "e4"),
            _event("reasoning", {}, "e5"),
            "not json at all",
            {"no_type": True},
        ],
    )
    actions, offset, _ = _read_new_forward_events(events_file, 0, set(), "a", "")
    assert actions == []
    assert offset == events_file.stat().st_size


def test_missing_event_id_skipped(tmp_path: Path) -> None:
    events_file = tmp_path / "events.jsonl"
    events_file.write_text(json.dumps({"type": "user.message", "data": {"content": "x"}}) + "\n")
    actions, _, _ = _read_new_forward_events(events_file, 0, set(), "a", "")
    assert actions == []


def test_partial_line_not_consumed_until_newline(tmp_path: Path) -> None:
    events_file = tmp_path / "events.jsonl"
    head = json.dumps(_event("user.message", {"content": "hi"}, "u1")) + "\n"
    events_file.write_text(head + '{"type":"user.mess')
    actions, offset, _ = _read_new_forward_events(events_file, 0, set(), "a", "")
    assert len(actions) == 1
    assert offset == len(head.encode())  # partial tail left for the next read


def test_dedup_skips_seen_uuids(tmp_path: Path) -> None:
    events_file = tmp_path / "events.jsonl"
    _write_lines(events_file, [_event("user.message", {"content": "hi"}, "u1")])
    actions, _, _ = _read_new_forward_events(events_file, 0, {"u1"}, "a", "")
    assert actions == []


def test_truncation_rewinds_offset(tmp_path: Path) -> None:
    events_file = tmp_path / "events.jsonl"
    _write_lines(events_file, [_event("user.message", {"content": "new"}, "u2")])
    # offset beyond EOF → rewind to 0 and re-read.
    actions, offset, _ = _read_new_forward_events(events_file, 10_000, set(), "a", "")
    assert len(actions) == 1 and offset == events_file.stat().st_size


def test_missing_file_returns_empty(tmp_path: Path) -> None:
    actions, offset, _ = _read_new_forward_events(tmp_path / "nope.jsonl", 0, set(), "a", "")
    assert actions == [] and offset == 0


def test_state_round_trip_and_clear(tmp_path: Path) -> None:
    state = _ForwardState(offset=42, seen_uuids=["a", "b"], last_assistant_text="hi")
    assert _write_state(tmp_path, state) is True
    loaded = _read_state(tmp_path)
    assert loaded.offset == 42
    assert loaded.seen_uuids == ["a", "b"]
    assert loaded.last_assistant_text == "hi"
    clear_copilot_bridge_state(tmp_path)
    assert _read_state(tmp_path).offset == 0


async def test_a_rate_limit_holds_every_post_and_loses_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A proxy asks for a minute: one post meets it, and the rest follow once and in order."""
    now = 0.0
    posts: list[tuple[float, str]] = []

    async def wait(seconds: float) -> None:
        nonlocal now
        now += seconds

    def answer(request: httpx.Request) -> httpx.Response:
        event = json.loads(request.content)
        posts.append((now, event["data"].get("item_type") or event["data"]["status"]))
        if len(posts) == 1:
            return httpx.Response(429, headers={"Retry-After": "60"})
        return httpx.Response(202, json={})

    monkeypatch.setattr(http_retry, "_clock", lambda: now)
    monkeypatch.setattr(held_posts, "_sleep", wait)
    monkeypatch.setattr(held_posts, "_gate", http_retry.RateLimitGate())
    # The mode reporter has a client of its own.
    monkeypatch.setattr(copilot_running_mode, "report_terminal", AsyncMock())
    monkeypatch.setattr(
        "omnigent.cli_auth.open_server_client",
        lambda base_url, **_: httpx.AsyncClient(
            base_url=base_url, transport=httpx.MockTransport(answer)
        ),
    )
    events_file = tmp_path / "events.jsonl"
    events_file.touch()
    with caplog.at_level(logging.WARNING):
        mirror = asyncio.create_task(
            forward_copilot_events_to_session(
                base_url="http://server.invalid",
                headers={},
                session_id="conv_1",
                bridge_dir=tmp_path / "bridge",
                agent_name="copilot-native-ui",
                events_file=events_file,
                poll_interval_s=0.01,
            )
        )
        await poll_until_async(lambda: (tmp_path / "bridge").exists())
        _write_lines(
            events_file,
            [
                _event("user.message", {"content": "fix it"}, "u1"),
                _event("assistant.message", {"content": "Done."}, "a1"),
                _event("assistant.turn_end", {"turnId": "0"}, "e1"),
            ],
        )
        try:
            await poll_until_async(lambda: posts[-1:] == [(now, "idle")])
            await asyncio.sleep(0.05)
        finally:
            mirror.cancel()
    assert [at for at, _ in posts].count(0.0) == 1
    assert min(at for at, _ in posts[1:]) >= 60
    # The refused post goes again, then the others.
    assert posts[0][1] == posts[1][1]
    kinds = [kind for _, kind in posts[1:]]
    assert [kind for kind in kinds if kind != "running"] == ["message", "message", "idle"]
    assert [record.message for record in caplog.records if "forwarder" in record.message] == []
    assert len([r for r in caplog.records if r.name == held_posts.__name__]) == 1
