"""A message that a person sends while an ACP agent, such as Copilot's CLI, works on a turn."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest

from omnigent._fork import copilot_acp_live_messages as live
from omnigent._fork import patches
from omnigent.inner.acp_executor import AcpAgentConfig, AcpExecutor
from omnigent.inner.executor import ExecutorEvent, InjectionDeliveryAmbiguous, TurnComplete
from omnigent.inner.native_attachments import FRAMEWORK_NOTICE_BLOCK_TYPE
from omnigent.runtime.harnesses._executor_adapter import _extract_injection_content
from tests._helpers.asking_turn import AskingTurn

patches.install()

_TEXT = {"type": "input_text", "text": "Also the logout"}
_IMAGE = {"type": "input_image", "image_url": "data:image/png;base64,AAAA"}
_NOTICE = {"type": FRAMEWORK_NOTICE_BLOCK_TYPE, "context": "Sent by another person."}


class _Agent:
    """An ACP agent whose prompt stays open until the test ends it."""

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        *,
        steers: bool = True,
        command: str = "example --acp",
    ) -> None:
        config = AcpAgentConfig(command=command, omnigent_mcp=False)
        self.prompts: list[dict[str, Any]] = []
        self.cancel = asyncio.Event()
        self.executor = AcpExecutor(config)
        self.stdout = asyncio.StreamReader()
        self.steers = steers
        self.outcome: dict[str, object] | None = {"result": {"outcome": "injected"}}
        self.steered: list[dict[str, Any]] = []
        self.prompt: asyncio.Future[int] = asyncio.get_running_loop().create_future()
        process = SimpleNamespace(returncode=None, stdout=self.stdout)
        monkeypatch.setattr(self.executor, "_proc", process)
        monkeypatch.setattr(self.executor, "_send", self._answer)

    def _say(self, **message: object) -> None:
        self.stdout.feed_data(json.dumps({"jsonrpc": "2.0", **message}).encode() + b"\n")

    async def _answer(self, request: dict[str, Any]) -> None:
        method, answer = request["method"], {"result": {"sessionId": "s"}}
        if method == "initialize" and self.steers:
            answer = {"result": {"_meta": {"steering": {"supported": True}}}}
        elif method == "session/new" and self.prompts:
            answer = {"result": {"sessionId": "replacement"}}
        elif method == "session/prompt":
            self.prompts.append(request["params"])
            self.prompt.set_result(request["id"])
            return
        elif method == "_session/steering":
            self.steered.append(request["params"])
            if self.outcome is None:
                return
            answer = self.outcome
        elif method == "session/cancel":
            self.cancel.set()
            return
        self._say(id=request["id"], **answer)

    async def _pass_on(self) -> None:
        """One turn's messages, as the harness passes them to the executor."""
        while True:
            content, taken = await self.messages.get()
            keep = self.executor.preserves_message_content_blocks()
            sent = [{"type": "message", "role": "user", "content": content}]
            content = _extract_injection_content(sent, preserve_content_blocks=keep)
            try:
                taken.set_result(
                    bool(content) and await self.executor.enqueue_session_message("key", content)
                )
            except InjectionDeliveryAmbiguous as exc:
                taken.set_exception(exc)

    def open(self) -> None:
        """Begin a turn whose prompt is not out yet."""
        self.messages: asyncio.Queue[tuple[Any, asyncio.Future[bool]]] = asyncio.Queue()
        self.watcher = asyncio.create_task(self._pass_on())

    async def begin(self) -> None:
        self.open()
        await self.send_prompt()

    async def send_prompt(self) -> None:
        async def turn() -> list[ExecutorEvent]:
            messages = [{"role": "user", "content": "Fix the login"}]
            return [event async for event in self.executor.run_turn(messages, [], "")]

        self.prompt = asyncio.get_running_loop().create_future()
        self.reader = asyncio.create_task(self.executor._read_stdout())
        self.turn = asyncio.create_task(turn())
        await asyncio.wait_for(asyncio.shield(self.prompt), 5)

    async def end(self) -> None:
        self._say(id=self.prompt.result(), result={"stopReason": "end_turn"})
        events = await asyncio.wait_for(self.turn, 5)
        assert not await self.message("Too late")
        self.reader.cancel()
        self.watcher.cancel()
        assert [type(event) for event in events] == [TurnComplete]

    async def message(self, content: Any) -> bool:
        taken: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
        self.messages.put_nowait((content, taken))
        return await taken


@pytest.mark.parametrize("reason", ["cancelled", "end_turn", None])
async def test_only_a_settled_copilot_turn_keeps_its_session(
    monkeypatch: pytest.MonkeyPatch, reason: str | None
) -> None:
    from unittest.mock import AsyncMock

    from omnigent.inner import acp_copilot_policy_hook as hook
    from omnigent.runtime.harnesses import _executor_adapter as adapter
    from omnigent.runtime.harnesses._scaffold import TurnContext
    from omnigent.server.schemas import CreateResponseRequest

    agent = _Agent(monkeypatch, command="copilot --acp")
    executor = agent.executor
    monkeypatch.setattr(executor, "close", AsyncMock())
    monkeypatch.setattr(adapter, "_INTERRUPT_SETTLE_TIMEOUT_S", 0.5 if reason else 0.05)
    harness = adapter.ExecutorAdapter(executor_factory=lambda: executor, session_key="key")
    ctx = TurnContext(response_id="r", event_queue=asyncio.Queue(), cancelled=asyncio.Event())
    harness._in_flight["r"] = ctx
    reader = asyncio.create_task(executor._read_stdout())
    request = CreateResponseRequest(model="test", input="Fix the login")
    turn = asyncio.create_task(harness.run_turn(request, ctx))
    try:
        prompt = await asyncio.wait_for(agent.prompt, 5)
        args = {"command": "echo example"}
        params = {
            "toolCall": {"toolCallId": "call", "kind": "execute", "rawInput": args},
            "options": [{"kind": "allow_once", "optionId": "once"}],
        }
        hook.note_accepted(executor, "call", args)
        assert hook.was_accepted(executor, params)
        stop = asyncio.create_task(harness._handle_interrupt_event())
        await asyncio.wait_for(agent.cancel.wait(), 5)
        if reason:
            assert not stop.done()
            deadline = executor._cancel_grace_deadline
            assert await executor.interrupt_session("key")
            assert deadline == executor._cancel_grace_deadline
            agent._say(id=prompt, result={"stopReason": reason})
        await asyncio.wait_for(stop, 5)
        if not reason:
            assert harness._executor is None
            assert await harness._prepare_turn_retry()
            return
        assert harness._executor is executor and turn.done()
        await turn
        agent.prompt = asyncio.get_running_loop().create_future()
        messages = [
            {"type": "message", "role": "user", "content": text}
            for text in ("Fix the login", "Continue")
        ]
        request = CreateResponseRequest(model="test", input=messages)
        ctx = TurnContext(
            response_id="next", event_queue=asyncio.Queue(), cancelled=asyncio.Event()
        )
        turn = asyncio.create_task(harness.run_turn(request, ctx))
        next_prompt = await asyncio.wait_for(agent.prompt, 5)
        assert [p["sessionId"] for p in agent.prompts] == ["s", "s"]
        assert agent.prompts[-1]["prompt"] == [{"type": "text", "text": "Continue"}]
        assert not hook.was_accepted(executor, params)
        agent._say(id=next_prompt, result={"stopReason": "end_turn"})
        await asyncio.wait_for(turn, 5)
    finally:
        turn.cancel()
        reader.cancel()
        await asyncio.gather(turn, reader, return_exceptions=True)


async def test_late_approval_and_tool_result_do_not_follow_the_next_prompt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnigent.inner import acp_copilot_policy_hook as hook
    from omnigent.inner.acp_assisted import AssistedGate

    executor = _Agent(monkeypatch, command="copilot --acp").executor
    executor._active_prompt_request_id = 1
    executor._session_id = "s"
    gate = AssistedGate(executor)
    waiting = asyncio.Event()
    release = asyncio.Event()
    phases = []

    async def evaluate(phase: str, data: dict) -> Any:
        phases.append(phase)
        if phase == "PHASE_TOOL_CALL":
            return SimpleNamespace(action="POLICY_ACTION_ASK")
        await release.wait()
        return SimpleNamespace(action="POLICY_ACTION_DENY", reason="old result")

    async def approve(name: str, arguments: dict) -> bool:
        waiting.set()
        await release.wait()
        return True

    monkeypatch.setattr(executor, "_policy_evaluator", evaluate)
    monkeypatch.setattr(executor, "_elicitation_handler", approve)
    call = {"toolName": "bash", "toolCallId": "call", "toolArgs": {"command": "echo example"}}
    result = {**call, "toolResult": "example"}
    post = asyncio.create_task(gate._finished(result))
    decision = asyncio.create_task(gate.decide(call))
    await asyncio.wait_for(waiting.wait(), 5)
    assert await executor.interrupt_session("key")
    assert await gate._finished(result) == {}
    assert phases == ["PHASE_TOOL_RESULT", "PHASE_TOOL_CALL"]
    executor._active_prompt_request_id = 2
    release.set()
    assert await post == {}
    assert (await decision or {}).get("permissionDecision") == "deny"
    assert not getattr(executor, hook._ACCEPTED_ATTR)
    assert not getattr(executor, hook._JUDGED_ATTR)


async def test_stopped_prompt_refuses_permission_and_file_requests(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unittest.mock import AsyncMock

    executor = _Agent(monkeypatch, command="copilot --acp").executor
    executor._active_prompt_request_id = 1
    executor._session_id = "s"
    assert await executor.interrupt_session("key")
    send = AsyncMock()
    handle = AsyncMock()
    monkeypatch.setattr(executor, "_send", send)
    monkeypatch.setattr(executor, "_fs_delegation", True)
    for name in ("_decide_permission", "_handle_fs_read", "_handle_fs_write"):
        monkeypatch.setattr(executor, name, handle)
    for method in ("session/request_permission", "fs/read_text_file", "fs/write_text_file"):
        await executor._respond_to_agent_request({"id": 7, "method": method, "params": {}})
        reply = send.await_args.args[0]
        if method == "session/request_permission":
            assert reply["result"]["outcome"]["outcome"] == "cancelled"
        else:
            assert reply["error"]["code"] == -32800
    handle.assert_not_awaited()


async def test_a_message_joins_the_running_turn_once(monkeypatch: pytest.MonkeyPatch) -> None:
    agent = _Agent(monkeypatch)
    await agent.begin()

    assert agent.executor.supports_live_message_queue()
    assert await agent.message("Also the logout")
    assert await agent.message([{**_TEXT, "text": "And the tests"}])

    assert [params["prompt"][0]["text"] for params in agent.steered] == [
        "Also the logout",
        "And the tests",
    ]
    assert agent.steered[0]["sessionId"] == "s"
    # An agent that would start a turn of its own must not: nobody would read it.
    assert agent.steered[0]["_meta"] == {"steering": {"idleBehavior": "promptRequired"}}
    await agent.end()


@pytest.mark.parametrize("early", ["Use the old form", [_IMAGE]], ids=["text", "image"])
async def test_no_message_overtakes_one_that_came_before_the_prompt(
    monkeypatch: pytest.MonkeyPatch, early: Any
) -> None:
    agent = _Agent(monkeypatch)
    for _ in range(2):
        agent.open()
        assert not await agent.message(early)
        await agent.send_prompt()
        assert not await agent.message("No, the new one")
        await agent.end()
    assert agent.steered == []


@pytest.mark.parametrize(
    "content",
    ["/compact", " \u200b/plan it", [_TEXT, _IMAGE], [_TEXT, _NOTICE], "  "],
    ids=["command", "hidden-command", "image", "sender", "nothing"],
)
async def test_what_the_running_turn_cannot_take_waits_and_so_does_all_behind_it(
    monkeypatch: pytest.MonkeyPatch, content: Any
) -> None:
    agent = _Agent(monkeypatch)
    # A turn's own input keeps the shape it has upstream.
    assert not agent.executor.preserves_message_content_blocks()
    await agent.begin()
    assert agent.executor.preserves_message_content_blocks()

    assert not await agent.message(content)
    assert not await agent.message("Behind it")
    assert agent.steered == []

    await agent.end()
    await agent.begin()
    assert await agent.message("In the next turn")
    await agent.end()


@pytest.mark.parametrize(
    "outcome",
    [
        {"result": {"outcome": "promptRequired", "reason": "noRunningTurn"}},
        {"error": {"code": -32601, "message": "Method not found"}},
    ],
    ids=["turn-just-ended", "refused"],
)
async def test_a_message_that_the_agent_does_not_take_comes_with_the_next_turn(
    monkeypatch: pytest.MonkeyPatch, outcome: dict[str, object]
) -> None:
    agent = _Agent(monkeypatch)
    agent.outcome = outcome
    await agent.begin()
    assert not await agent.message("Also the logout")
    await agent.end()


async def test_an_agent_that_does_not_steer_and_a_stopped_turn_get_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    other = _Agent(monkeypatch, steers=False)
    await other.begin()
    assert not await other.message("Also the logout")
    await other.end()

    stopped = _Agent(monkeypatch)
    assert not stopped.executor.resumes_after_interrupt()
    await stopped.begin()
    assert await stopped.executor.interrupt_session("key")
    assert not await stopped.message("Something else")
    await stopped.end()
    assert other.steered == stopped.steered == []


@pytest.mark.parametrize("how", ["card", "policy"])
async def test_no_message_joins_a_turn_that_waits_for_a_person(
    monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    agent = _Agent(monkeypatch)
    await agent.begin()
    turn = AskingTurn(agent.executor, "key")
    assert await turn.message("Before the question")
    await turn.ask(how)
    assert not await turn.message("Beside the question")
    await turn.answer()
    # It must not overtake the one that waits for the next turn.
    assert not await turn.message("Behind it")
    turn.end()
    assert [params["prompt"][0]["text"] for params in agent.steered] == ["Before the question"]

    following = AskingTurn(agent.executor, "key")
    assert await following.message("In a later turn")
    following.end()
    await agent.end()


async def test_a_message_without_an_answer_is_not_sent_twice(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(live, "_ANSWER_S", 0.01)
    agent = _Agent(monkeypatch)
    agent.outcome = None
    await agent.begin()
    with pytest.raises(InjectionDeliveryAmbiguous):
        await agent.message("Also the logout")
    await agent.end()


async def test_a_message_that_dies_with_the_agent_comes_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    agent = _Agent(monkeypatch)
    agent.outcome = None
    await agent.begin()
    sending = asyncio.create_task(agent.message("Also the logout"))
    while not agent.steered:
        await asyncio.sleep(0)
    agent.stdout.feed_eof()
    assert not await asyncio.wait_for(sending, 5)
    agent.turn.cancel()
    agent.watcher.cancel()
    await asyncio.gather(agent.turn, agent.reader, return_exceptions=True)
