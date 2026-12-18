"""Harness-owned child accounting."""

import asyncio
import json
from pathlib import Path

import httpx
import pytest

from omnigent.harnesses.claude_native.bridge import read_transcript_items_from_offset
from omnigent.harnesses.codex_native import forwarder
from omnigent.inner.copilot_executor import CopilotExecutor
from omnigent.inner.executor import SubAgentCompleted, SubAgentStarted, TurnComplete
from omnigent.runner.acp_subagent_sessions import _complete_acp_subagent_child
from tests.harnesses.claude_native.forwarder.test_subagent_delivery import (
    _subagent_assistant_record,
)
from tests.inner.test_copilot_executor import _ev, _FakeEvent, _install_fake_copilot, _user


def test_claude_cost_includes_child_once(db_uri: str) -> None:
    from omnigent.server.routes._sessions.orchestration import _persist_native_cumulative_usage
    from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
    from tests.server.routes.test_native_usage_attribution import _AGENT_ID, _CHILD, _usage

    store = SqlAlchemyConversationStore(db_uri)
    parent = store.create_conversation(title="parent", agent_id=_AGENT_ID)
    for total in (0.5, 0.5, 1.0):
        _persist_native_cumulative_usage(
            parent.id,
            {
                "model": "parent",
                "cumulative_cost_usd": total,
                "subagent_costs_usd": {_CHILD: 0.25},
                "subagent_models": {_CHILD: "child"},
            },
            store,
        )
    usage = _usage(store, parent.id)
    assert usage["total_cost_usd"] == 1.0
    assert usage["by_model"]["child"]["total_cost_usd"] == 0.25
    assert usage["by_model"]["parent"]["total_cost_usd"] == 0.75


@pytest.mark.parametrize("effort", [None, "high"])
def test_claude_sidechain(tmp_path: Path, effort: str | None) -> None:
    path = tmp_path / "child.jsonl"
    record = _subagent_assistant_record("answer", "claude-haiku-4-5")
    record["effortLevel"] = effort
    path.write_text(json.dumps(record) + "\n", encoding="utf-8")
    result = read_transcript_items_from_offset(
        path,
        0,
        start_line=0,
        agent_name="child",
        current_response_id=None,
        include_sidechains=True,
    )
    assert (result.latest_model, result.latest_effort) == ("claude-haiku-4-5", effort)


@pytest.mark.asyncio
async def test_codex_child_settings() -> None:
    state = forwarder._CodexForwarderState(model="parent", effort="low")
    assert state.child_model("thread") is None
    state.note_child_model(
        "thread", {"model": "child", "reasoningEffort": "high"}, source="snapshot"
    )
    state.note_child_thread("thread", "conv_child")
    posts = []

    def handle(request: httpx.Request) -> httpx.Response:
        posts.append((request.url.path, json.loads(request.content)["data"]))
        return httpx.Response(200, json={})

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handle), base_url="https://example.test"
    ) as client:
        forwarder._queue_child_model_sync(client, state, "thread")
        await state.close_child_streams()
    assert posts == [
        ("/v1/sessions/conv_child/events", {"model": "child"}),
        ("/v1/sessions/conv_child/events", {"reasoning_effort": "high"}),
    ]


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
    child = next(event for event in events if isinstance(event, SubAgentCompleted))
    parent = next(event for event in events if isinstance(event, TurnComplete))
    assert parent.usage and parent.usage["total_tokens"] == 1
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
        await _complete_acp_subagent_child(
            client,
            child_id_future=future,
            child_key=child.child_key,
            ok=child.ok,
            summary=child.summary,
            model=child.model,
            reasoning_effort=child.reasoning_effort,
            usage=child.usage,
        )
    assert posts["external_model_change"] == {"model": "child"}
    assert posts["external_reasoning_effort_change"] == {"reasoning_effort": "high"}
    assert posts["external_session_usage"] == {
        "model": "child",
        "cumulative_input_tokens": 10,
        "cumulative_output_tokens": 2,
    }
