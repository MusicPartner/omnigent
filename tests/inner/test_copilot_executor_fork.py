"""Fork-owned tests for copilot_executor, kept out of the upstream test file."""

from __future__ import annotations

import asyncio
import logging
import sys
from types import SimpleNamespace

import pytest

from omnigent.inner import copilot_executor, copilot_sdk_session
from omnigent.inner.copilot_executor import CopilotExecutor, CopilotProviderConfig
from omnigent.inner.copilot_provider import wrap_build_copilot_executor
from omnigent.inner.executor import ExecutorConfig, ExecutorError, Message
from omnigent.runner import create_runner_app
from omnigent.runtime.harnesses._executor_adapter import ExecutorAdapter
from omnigent.runtime.harnesses._scaffold import TurnContext
from omnigent.server.schemas import CreateResponseRequest
from tests.inner.test_copilot_executor import (
    _ev,
    _FakeSession,
    _install_fake_copilot,
    _perm_request,
    _user,
)
from tests.inner.test_copilot_executor_hook import _recording_evaluator
from tests.inner.test_copilot_provider import _handoff
from tests.runner.conftest import _FakeProcessManager, _runner_client
from tests.runner.helpers import NullServerClient


@pytest.mark.parametrize(
    "prompt", ["Describe this image", ""], ids=["text-and-image", "image-only"]
)
@pytest.mark.parametrize("recreate", [False, True], ids=["warm", "effort-change"])
async def test_send_user_image_as_inline_attachment(
    monkeypatch: pytest.MonkeyPatch, prompt: str, recreate: bool
) -> None:
    state = _install_fake_copilot(monkeypatch, [[_ev("ASSISTANT_MESSAGE", content="done")]])
    send = _FakeSession.send_and_wait
    received = []

    async def send_with_attachments(session, prompt, *, timeout, attachments=None):
        received.append((session.session_id, attachments))
        return await send(session, prompt, timeout=timeout)

    monkeypatch.setattr(_FakeSession, "send_and_wait", send_with_attachments)
    message = _user(prompt)
    message["content"] = [{"type": "input_text", "text": prompt}] if prompt else []
    message["content"].append({"type": "input_image", "image_url": "data:image/png;base64,QUJD"})
    reply: Message = {"role": "assistant", "content": "done"}
    config = ExecutorConfig(extra={"reasoning_effort": "high"}) if recreate else None
    executor = CopilotExecutor(github_token="fixture-token")
    try:
        _ = [event async for event in executor.run_turn([message], [], "")]
        history = [message, reply, _user("next")]
        _ = [event async for event in executor.run_turn(history, [], "", config)]
    finally:
        await executor.close()

    first, second = state["sent"]
    assert first == prompt
    image = [{"type": "blob", "mimeType": "image/png", "data": "QUJD"}]
    if recreate:
        assert "assistant: done\nuser: next" in second
        assert received == [("sdk-session-1", image), ("sdk-session-2", image)]
    else:
        assert second == "next"
        assert received == [("sdk-session-1", image), ("sdk-session-1", None)]


@pytest.mark.parametrize("action", ["accept", "decline", "cancel"])
async def test_parallel_permissions_only_resolve_the_answered_call(
    monkeypatch: pytest.MonkeyPatch, action: str
) -> None:
    state = _install_fake_copilot(
        monkeypatch,
        [[_ev("ASSISTANT_MESSAGE_DELTA", deltaContent=text)] for text in ("done", "next")],
    )
    monkeypatch.setattr(
        sys.modules["copilot"],
        "ModelCapabilitiesOverride",
        SimpleNamespace(from_dict=dict),
        raising=False,
    )
    for name, value in _handoff().items():
        monkeypatch.setenv(name, value)
    executor = wrap_build_copilot_executor(lambda: CopilotExecutor(github_token="fixture-token"))()
    executor._policy_evaluator = _recording_evaluator()
    adapter = ExecutorAdapter(lambda: executor, harness_label="Copilot")
    harness = adapter.build()
    harness.state.conversation_id = "conv1"
    events = asyncio.Queue()
    ctx = TurnContext("first", events, asyncio.Event())
    adapter._in_flight[ctx.response_id] = ctx
    send = _FakeSession.send_and_wait
    decisions = []

    async def send_with_permissions(session, prompt, *, timeout):
        if not state["sent"]:
            request = state["create_kwargs"][0]["permissions"]["on_request"]
            calls = (
                request(_perm_request("shell", fullCommandText=command), {})
                for command in ("pwd", "ls", "whoami")
            )
            decisions.extend(await asyncio.gather(*calls))
        return await send(session, prompt, timeout=timeout)

    monkeypatch.setattr(_FakeSession, "send_and_wait", send_with_permissions)
    message = CreateResponseRequest(model="test-agent", input="hello")
    async with _runner_client(harness) as client, asyncio.timeout(10):
        app = create_runner_app(
            process_manager=_FakeProcessManager(client), server_client=NullServerClient()
        )
        async with _runner_client(app) as runner, asyncio.TaskGroup() as tasks:
            tasks.create_task(adapter.run_turn(message, ctx))
            ids = [(await events.get()).elicitation_id for _ in range(3)]
            for index, answer in ((1, action), (0, "accept"), (2, "accept")):
                data = {"elicitation_id": ids[index], "action": answer}
                result = await runner.post(
                    "/v1/sessions/conv1/events", json={"type": "approval", "data": data}
                )
                assert not ctx.cancelled.is_set()
                assert result.status_code == 204
                resolved = await events.get()
                assert (resolved.elicitation_id, resolved.action) == (ids[index], answer)
    expected = "approve-once" if action == "accept" else "reject"
    assert [decision.kind for decision in decisions] == ["approve-once", expected, "approve-once"]
    await adapter.run_turn(message, TurnContext("second", events, asyncio.Event()))
    replies = (events.get_nowait() for _ in range(events.qsize()))
    assert [event.delta for event in replies if event.type == "response.output_text.delta"] == [
        "done",
        "next",
    ]
    assert len(state["create_kwargs"]) == 1
    assert state["aborted"] == 0
    await executor.close()


async def test_close_reaps_only_owned_copilot_sessions_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = _install_fake_copilot(monkeypatch, [[], []])
    ex = CopilotExecutor(github_token="fixture-token")
    for session_id in ("first", "neighbor"):
        _ = [event async for event in ex.run_turn([_user("hi", session_id)], [], "")]
    await ex.close_session("first")
    assert state["session_closed"] == 1
    assert state["client_closed"] == 1
    assert set(ex._session_states) == {"neighbor"}
    await ex.close_session("first")
    await ex.close()
    await ex.close()
    assert state["session_closed"] == 2
    assert state["client_closed"] == 2
    assert ex._session_states == {}


async def test_a_stop_during_the_request_policy_check_ends_the_turn_quietly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = _install_fake_copilot(monkeypatch, [[]])
    ex = CopilotExecutor(github_token="fixture-token")

    async def stopped_while_checking(phase: str, _data: dict) -> SimpleNamespace:
        assert phase == "PHASE_LLM_REQUEST"
        await ex.interrupt_session("conv1")
        return SimpleNamespace(action="POLICY_ACTION_ALLOW")

    ex._policy_evaluator = stopped_while_checking
    assert [event async for event in ex.run_turn([_user("hi", "conv1")], [], "")] == []
    assert state["sent"] == [] and state["client_closed"] == 1
    # The next turn starts a new session.
    ex._policy_evaluator = None
    _ = [event async for event in ex.run_turn([_user("again", "conv1")], [], "")]
    assert len(state["sent"]) == 1
    await ex.close()


@pytest.mark.parametrize("stopped_in", ["start", "create_session", "resume_session"])
async def test_a_stop_while_the_session_opens_reaches_no_policy_check(
    monkeypatch: pytest.MonkeyPatch, stopped_in: str
) -> None:
    state = _install_fake_copilot(monkeypatch, [[], []])
    keys = iter(["fixture-key-1", "fixture-key-2"])

    async def mint(_command: str, **_kwargs: str) -> str:
        return next(keys)

    monkeypatch.setattr(copilot_executor, "_mint_gateway_token", mint)
    provider = CopilotProviderConfig(
        type="openai", base_url="https://llm.example.com", auth_command="unused"
    )
    ex = CopilotExecutor(model="fixture-model", provider=provider)
    if stopped_in == "resume_session":
        _ = [event async for event in ex.run_turn([_user("hi", "conv1")], [], "")]
        ex._session_states["conv1"].token_minted_at -= 3600
    client = sys.modules["copilot"].CopilotClient
    original = getattr(client, stopped_in)

    async def stopped(*args: object, **kwargs: object) -> object:
        result = await original(*args, **kwargs)
        await ex.interrupt_session("conv1")
        return result

    monkeypatch.setattr(client, stopped_in, stopped)
    ex._policy_evaluator = _recording_evaluator()
    before = len(state["sent"])
    assert [event async for event in ex.run_turn([_user("go", "conv1")], [], "")] == []
    assert len(state["sent"]) == before
    assert ex._policy_evaluator.seen == []
    await ex.close()


async def _run_aborted_turn(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, before_abort: str | None
) -> list[logging.LogRecord]:
    """Run a turn whose send fails with the SDK's abort error; return the failure logs."""
    _install_fake_copilot(monkeypatch, [[]])
    ex = CopilotExecutor(github_token="fixture-token")
    original = ex._ensure_session

    async def ensure(state, *args, **kwargs):
        await original(state, *args, **kwargs)

        async def send_and_wait(*_a: object, **_k: object) -> None:
            if before_abort == "interrupt":
                await ex.interrupt_session("conv1")
            elif before_abort == "close":
                state_key = next(iter(ex._session_states))
                await ex.close_session(state_key)
            elif before_abort == "refuse":
                ex._sdk.approval_refused = True
            raise RuntimeError("Session aborted before response completed")

        state.session.send_and_wait = send_and_wait

    monkeypatch.setattr(ex, "_ensure_session", ensure)
    ex._sdk.approval_refused = before_abort == "refuse-earlier-turn"
    with caplog.at_level(logging.INFO, logger="omnigent.inner.copilot_executor"):
        _ = [event async for event in ex.run_turn([_user("hi", "conv1")], [], "")]
    return [r for r in caplog.records if "copilot-sdk turn" in r.getMessage()]


@pytest.mark.parametrize("before_abort", ["interrupt", "refuse"])
async def test_user_abort_is_logged_at_info_without_traceback(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, before_abort: str
) -> None:
    (record,) = await _run_aborted_turn(monkeypatch, caplog, before_abort)
    assert record.levelno == logging.INFO
    assert record.exc_info is None


@pytest.mark.parametrize("before_abort", [None, "refuse-earlier-turn"])
async def test_unexplained_abort_is_still_logged_as_an_error(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, before_abort: str | None
) -> None:
    (record,) = await _run_aborted_turn(monkeypatch, caplog, before_abort)
    assert record.levelno == logging.ERROR
    assert record.exc_info is not None


async def test_session_close_mid_turn_is_logged_at_info_without_traceback(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    (record,) = await _run_aborted_turn(monkeypatch, caplog, "close")
    assert record.levelno == logging.INFO
    assert record.exc_info is None


@pytest.mark.parametrize(("ceiling", "expected_base"), [(123.0, 123.0), (0.0, 7 * 24 * 3600.0)])
async def test_send_bound_outlasts_an_overridden_turn_ceiling(
    monkeypatch: pytest.MonkeyPatch, ceiling: float, expected_base: float
) -> None:
    """Copilot's wait outlasts the runtime turn ceiling (a week when disabled)."""
    from omnigent.runtime.harnesses import _scaffold

    monkeypatch.setattr(_scaffold, "_TURN_ABSOLUTE_TIMEOUT_S", ceiling)
    _install_fake_copilot(monkeypatch, [[_ev("ASSISTANT_MESSAGE", content="done")]])
    timeouts: list[float] = []
    send = _FakeSession.send_and_wait

    async def record_timeout(session, prompt, *, timeout, attachments=None):
        timeouts.append(timeout)
        return await send(session, prompt, timeout=timeout)

    monkeypatch.setattr(_FakeSession, "send_and_wait", record_timeout)
    executor = CopilotExecutor(github_token="fixture-token")
    try:
        _ = [event async for event in executor.run_turn([_user("hi")], [], "")]
    finally:
        await executor.close()

    assert timeouts == [expected_base + copilot_sdk_session._SEND_TIMEOUT_MARGIN_S]


async def test_the_cli_does_not_inherit_the_workers_own_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The command that prints a static provider key contains the key."""
    for name, value in {
        "HARNESS_COPILOT_PROVIDER_BASE_URL": "https://llm.example.com",
        "HARNESS_COPILOT_PROVIDER_AUTH_COMMAND": "printf %s fixture-key",
        "HARNESS_COPILOT_GITHUB_TOKEN": "fixture-token",
        "COPILOT_FIXTURE": "kept",
    }.items():
        monkeypatch.setenv(name, value)
    state = _install_fake_copilot(monkeypatch, [[]])
    executor = CopilotExecutor(github_token="fixture-token")
    _ = [event async for event in executor.run_turn([_user("hi")], [], "")]
    await executor.close()
    env = state["client_kwargs"][0]["runtime"]["env"]
    assert not [name for name in env if name.upper().startswith("HARNESS_COPILOT_")]
    assert not [name for name, value in env.items() if "fixture-key" in value]
    assert env["COPILOT_FIXTURE"] == "kept"


@pytest.mark.parametrize(
    ("model", "wire_model"),
    [("claude-sonnet-4-6", "claude-sonnet-4-6"), (None, None)],
    ids=["provider-model", "no-model"],
)
async def test_compatible_provider_session_uses_the_sdk_2_byok_options(
    monkeypatch: pytest.MonkeyPatch, model: str | None, wire_model: str | None
) -> None:
    """A provider uses the SDK 2 session options, keeps its own model id and needs one."""

    async def mint(command: str, **kwargs: str) -> str:
        return "fixture-key"

    monkeypatch.setattr(copilot_executor, "_mint_gateway_token", mint)
    state = _install_fake_copilot(monkeypatch, [[_ev("ASSISTANT_MESSAGE", content="ok")]])
    provider = CopilotProviderConfig(
        type="anthropic", base_url="https://llm.example.com", auth_command="unused"
    )
    executor = CopilotExecutor(model=model, provider=provider)
    try:
        events = [event async for event in executor.run_turn([_user("hi")], [], "")]
    finally:
        await executor.close()

    if wire_model is None:
        [error] = [event for event in events if isinstance(event, ExecutorError)]
        assert "needs a model" in error.message
        assert state["create_kwargs"] == []
        return
    assert state["client_kwargs"][0]["github"] == {"use_logged_in_user": False}
    [create_kwargs] = state["create_kwargs"]
    assert create_kwargs["model"] == f"omnigent/{wire_model}"
    [provider_entry] = create_kwargs["inference"]["providers"]
    assert provider_entry["api_key"] == "fixture-key"
    assert provider_entry["headers"] == {"Authorization": "Bearer fixture-key"}
