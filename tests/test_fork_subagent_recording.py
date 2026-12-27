"""Harness-owned child accounting."""

import asyncio
import json
from pathlib import Path

import httpx
import pytest

from omnigent._fork.copilot_sdk import complete_child
from omnigent.inner.copilot_executor import CopilotExecutor
from omnigent.inner.executor import (
    SubAgentCompleted,
    SubAgentStarted,
    SubAgentToolCall,
    TurnComplete,
)
from tests.harnesses.claude_native.forwarder.test_subagent_delivery import (
    _subagent_assistant_record,
)
from tests.inner.test_copilot_executor import _ev, _FakeEvent, _install_fake_copilot, _user


def _claude_record(message_id: str, block: dict[str, object], **usage: int) -> dict[str, object]:
    """One record of a Claude sub-agent transcript; a message has one per content block."""
    return {
        "isSidechain": True,
        "agentId": "worker",
        "type": "assistant",
        "uuid": f"{message_id}-{block['type']}",
        "requestId": f"req-{message_id}",
        "effort": "high",
        "perTurnEffort": "high",
        "message": {
            "id": message_id,
            "role": "assistant",
            "model": "claude-haiku-5-5",
            "content": [block],
            "usage": usage,
        },
    }


_FIRST_USAGE = {
    "input_tokens": 2,
    "cache_creation_input_tokens": 2700,
    "cache_read_input_tokens": 0,
    "output_tokens": 360,
}
_LAST_USAGE = {
    "input_tokens": 2,
    "cache_creation_input_tokens": 5400,
    "cache_read_input_tokens": 2700,
    "output_tokens": 130,
}
_FIRST_MESSAGE = [
    _claude_record("msg_1", {"type": "thinking", "thinking": "count"}, **_FIRST_USAGE),
    _claude_record(
        "msg_1",
        {"type": "tool_use", "id": "toolu_1", "name": "Glob", "input": {"pattern": "*.py"}},
        **_FIRST_USAGE,
    ),
]
_LAST_MESSAGE = [
    _claude_record("msg_2", {"type": "thinking", "thinking": "answer"}, **_LAST_USAGE),
    _claude_record("msg_2", {"type": "text", "text": "One file."}, **_LAST_USAGE),
]
# Each message once: 2 + 2700, then 2 + 5400 + 2700.
_CHILD_USAGE = {
    "model": "claude-haiku-5-5",
    "cumulative_input_tokens": 10804,
    "cumulative_cache_read_input_tokens": 2700,
    "cumulative_output_tokens": 490,
    "cumulative_cost_usd": 0.0,
}


@pytest.mark.asyncio
async def test_claude_child_reports_effort_and_each_message_once(tmp_path: Path) -> None:
    """The last message lands after the first report; its failed post is sent again."""
    from omnigent.harnesses.claude_native import forwarder
    from tests.harnesses.claude_native.forwarder._support import _seed_subagent_on_disk

    parent = tmp_path / "session.jsonl"
    parent.touch()
    child = _seed_subagent_on_disk(
        transcript_path=parent,
        subagent_id="worker",
        agent_type="counter",
        description="count",
        tool_use_id="call",
        transcript_records=_FIRST_MESSAGE,
    )
    state = forwarder.SubagentForwardState(
        subagents={"worker": forwarder.SubagentEntry("worker", "conv_child")}
    )
    reports: list[tuple[str, dict[str, object]]] = []
    usage_statuses = iter((202, 503, 202))

    def handle(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if isinstance(body, list):
            return httpx.Response(
                202, json=[{"queued": False, "item_id": str(i)} for i in range(len(body))]
            )
        if body["type"] in {"external_reasoning_effort_change", "external_session_usage"}:
            assert request.url.path == "/v1/sessions/conv_child/events"
            reports.append((body["type"], body["data"]))
            if body["type"] == "external_session_usage":
                return httpx.Response(next(usage_statuses), json={})
        return httpx.Response(202, json={})

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handle), base_url="https://example.test"
    ) as client:
        for new_records in ([], _LAST_MESSAGE, [], []):
            with child.open("a", encoding="utf-8") as stream:
                stream.writelines(json.dumps(record) + "\n" for record in new_records)
            await forwarder._forward_available_subagents(
                client=client,
                parent_session_id="conv_parent",
                bridge_dir=tmp_path,
                transcript_path=parent,
                state=state,
                agent_name="claude-native-ui",
                start_retry_tracker=forwarder._PostRetryTracker(),
                item_retry_tracker=forwarder._PostRetryTracker(),
                status_retry_tracker=forwarder._PostRetryTracker(),
            )
            state = forwarder._read_subagent_forward_state(tmp_path)

    first_usage = {
        **_CHILD_USAGE,
        "cumulative_input_tokens": 2702,
        "cumulative_cache_read_input_tokens": 0,
        "cumulative_output_tokens": 360,
    }
    assert reports == [
        ("external_reasoning_effort_change", {"reasoning_effort": "high"}),
        ("external_session_usage", first_usage),
        ("external_session_usage", _CHILD_USAGE),
        ("external_session_usage", _CHILD_USAGE),
    ]


def test_claude_parent_and_child_totals_count_everything_once(
    db_uri: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Claude bills a sub-agent in the parent's total, so the child adds tokens and no cost."""
    from omnigent.llms.context_window import ModelPricing
    from omnigent.runtime.policies.builder import load_session_usage
    from omnigent.server.routes._sessions.orchestration import (
        _agent_costs,
        _persist_native_cumulative_usage,
    )
    from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore

    monkeypatch.setattr(
        "omnigent.llms.context_window.fetch_model_pricing_with_provider",
        lambda *args, **kwargs: ModelPricing(input_per_token=0.01, output_per_token=0.01),
    )
    store = SqlAlchemyConversationStore(db_uri)
    agent_id = "0123456789abcdef" * 2
    parent = store.create_conversation(title="claude", agent_id=agent_id)
    child, unestimated = (
        store.create_conversation(
            kind="sub_agent", title=title, parent_conversation_id=parent.id, agent_id=agent_id
        )
        for title in ("counter:a", "counter:b")
    )
    _persist_native_cumulative_usage(
        parent.id,
        {
            "cumulative_cost_usd": 1.0,
            "policy_cost_usd": 1.2,
            "model": "claude-sonnet-5-6",
            "subagent_costs_usd": {child.id: 0.4},
        },
        store,
    )
    # A repeated report adds nothing.
    for session in (child, child, unestimated):
        _persist_native_cumulative_usage(session.id, dict(_CHILD_USAGE), store)

    totals = load_session_usage(parent.id, store)
    assert (totals["total_cost_usd"], totals["policy_cost_usd"]) == (1.0, 1.2)
    assert totals["total_tokens"] == 2 * (10804 + 490)
    assert totals["by_model"]["claude-sonnet-5-6"]["total_cost_usd"] == 1.0
    assert load_session_usage(child.id, store)["by_model"] == {
        "claude-haiku-5-5": {
            "input_tokens": 8104,
            "cache_read_input_tokens": 2700,
            "output_tokens": 490,
            "total_tokens": 11294,
            "total_cost_usd": 0.0,
        }
    }
    costs = {
        cost.id: (cost.cost_usd, cost.estimated_cost_usd)
        for cost in _agent_costs(store.list_spawn_tree_usage(parent.id, limit=10).data, parent.id)
    }
    assert costs == {
        parent.id: (1.0, None),
        child.id: (None, 0.4),
        unestimated.id: (0.0, None),
    }


@pytest.mark.asyncio
async def test_child_effort_posts_only_changes_and_retries_after_restart(tmp_path: Path) -> None:
    from omnigent.harnesses.claude_native import forwarder
    from tests.harnesses.claude_native.forwarder._support import _seed_subagent_on_disk

    parent = tmp_path / "session.jsonl"
    parent.touch()
    child = _seed_subagent_on_disk(
        transcript_path=parent,
        subagent_id="worker",
        agent_type="Explore",
        description="search",
        tool_use_id="call",
        transcript_records=[],
    )
    state = forwarder.SubagentForwardState(
        subagents={"worker": forwarder.SubagentEntry("worker", "conv_child")}
    )
    posts = []

    def handle(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if isinstance(body, list):
            return httpx.Response(
                202, json=[{"queued": False, "item_id": str(i)} for i in range(len(body))]
            )
        if body["type"] == "external_reasoning_effort_change":
            assert request.url.path == "/v1/sessions/conv_child/events"
            posts.append(body["data"]["reasoning_effort"])
            if len(posts) == 2:
                return httpx.Response(500)
        return httpx.Response(202, json={})

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handle), base_url="https://example.test"
    ) as client:
        for index, effort in enumerate(("high", "high", "low", None, None)):
            if effort:
                record = _subagent_assistant_record(f"answer-{index}", "claude-haiku-4-5")
                with child.open("a", encoding="utf-8") as stream:
                    stream.write(json.dumps({**record, "effort": effort}) + "\n")
            await forwarder._forward_available_subagents(
                client=client,
                parent_session_id="conv_parent",
                bridge_dir=tmp_path,
                transcript_path=parent,
                state=state,
                agent_name="claude-native-ui",
                start_retry_tracker=forwarder._PostRetryTracker(),
                item_retry_tracker=forwarder._PostRetryTracker(),
                status_retry_tracker=forwarder._PostRetryTracker(),
            )
            state = forwarder._read_subagent_forward_state(tmp_path)
            assert state.subagents["worker"].posted_effort == ("high" if index < 3 else "low")
    assert posts == ["high", "low", "low"]


@pytest.mark.asyncio
async def test_copilot_child_usage(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        _FakeEvent, "agent_id", property(lambda event: event._data.get("agentId")), raising=False
    )
    _install_fake_copilot(
        monkeypatch,
        [
            [
                _ev(
                    "SUBAGENT_STARTED",
                    agentId="worker",
                    toolCallId="call",
                    agentDisplayName="Worker",
                ),
                _ev(
                    "SUBAGENT_CONFIGURED", agentId="worker", model="child", reasoningEffort="high"
                ),
                _ev(
                    "ASSISTANT_USAGE",
                    agentId="worker",
                    model="child",
                    inputTokens=10,
                    outputTokens=2,
                ),
                _ev(
                    "TOOL_EXECUTION_START",
                    agentId="worker",
                    toolCallId="child-call",
                    toolName="view",
                    arguments={"path": "a.py"},
                ),
                _ev("ASSISTANT_MESSAGE", agentId="worker", content="found it"),
                _ev("SUBAGENT_COMPLETED", agentId="worker", toolCallId="call"),
                _ev("ASSISTANT_USAGE", model="parent", inputTokens=1),
                _ev("ASSISTANT_MESSAGE_DELTA", deltaContent="done"),
            ]
        ],
    )
    executor = CopilotExecutor(github_token="test")
    try:
        events = [event async for event in executor.run_turn([_user("run")], [], "SYS")]
    finally:
        await executor.close()
    assert SubAgentStarted(child_key="call", title="Worker") in events
    assert (
        SubAgentToolCall(
            child_key="call", call_id="child-call", name="view", args={"path": "a.py"}
        )
        in events
    )
    child = next(event for event in events if isinstance(event, SubAgentCompleted))
    assert child.summary == "found it"
    parent = next(event for event in events if isinstance(event, TurnComplete))
    assert parent.usage and parent.usage["total_tokens"] == 1
    from unittest.mock import Mock

    from omnigent.runtime.harnesses._executor_adapter import ExecutorAdapter
    from omnigent.runtime.harnesses._scaffold import _format_sse_event

    ctx = Mock()
    ExecutorAdapter._translate_event(Mock(), child, ctx)
    frame = _format_sse_event(ctx.emit.call_args.args[0])
    completion = json.loads(frame.split(b"data: ")[1])
    future = asyncio.get_running_loop().create_future()
    future.set_result("conv_child")
    posts = {}

    def handle(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/sessions/conv_child/events"
        body = json.loads(request.content)
        posts[body["type"]] = body["data"]
        return httpx.Response(200, json={})

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handle), base_url="https://example.test"
    ) as client:
        await complete_child(
            client,
            child_id_future=future,
            child_key=child.child_key,
            ok=child.ok,
            summary=child.summary,
            completion=completion,
        )
    assert posts["external_model_change"] == {"model": "child"}
    assert posts["external_reasoning_effort_change"] == {"reasoning_effort": "high"}
    assert posts["external_session_usage"] == {
        "model": "child",
        "cumulative_input_tokens": 10,
        "cumulative_output_tokens": 2,
    }
