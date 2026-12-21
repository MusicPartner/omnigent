"""Harness-owned child accounting."""

import asyncio
import json
from pathlib import Path

import httpx
import pytest

from omnigent._fork.copilot_sdk import complete_child
from omnigent.harnesses.claude_native.bridge import read_transcript_items_from_offset
from omnigent.inner.copilot_executor import CopilotExecutor
from omnigent.inner.executor import SubAgentCompleted, SubAgentStarted, TextChunk, TurnComplete
from tests.harnesses.claude_native.forwarder.test_subagent_delivery import (
    _subagent_assistant_record,
)
from tests.inner.test_copilot_executor import _ev, _FakeEvent, _install_fake_copilot, _user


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
                    stream.write(json.dumps({**record, "effortLevel": effort}) + "\n")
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
                _ev("ASSISTANT_MESSAGE_DELTA", agentId="worker", deltaContent="child text"),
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
    # The sub-agent's own streamed text never reaches the parent's answer.
    assert [e.text for e in events if isinstance(e, TextChunk)] == ["done"]
    child = next(event for event in events if isinstance(event, SubAgentCompleted))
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
