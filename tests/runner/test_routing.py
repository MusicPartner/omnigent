"""Tests for conversation-aware runner routing."""

from __future__ import annotations

import asyncio

import httpx
import pytest

from omnigent.entities import Conversation
from omnigent.errors import ErrorCode, OmnigentError
from omnigent.runner.routing import RunnerRouter, runner_dispatch_harness
from omnigent.runner.transport_locator import (
    LocalRunnerTransportLocator,
    WSTunnelRunnerTransportLocator,
)
from omnigent.runner.transports.ws_tunnel.frames import HelloFrame
from omnigent.runner.transports.ws_tunnel.registry import TunnelRegistry
from omnigent.spec import AgentSpec, ExecutorSpec, LLMConfig


class _FakeWebSocket:
    """Minimal WebSocket used only to register runner sessions."""

    def __init__(self) -> None:
        self.closed = False

    async def close(self, code: int = 1000, reason: str = "") -> None:
        """Record an attempt to close the runner-owned socket."""
        del code, reason
        self.closed = True

    async def send_text(self, data: str) -> None:
        """
        Accept a send call from the registry.

        :param data: Encoded tunnel frame.
        :returns: None.
        """
        del data

    async def receive_text(self) -> str:
        """
        Return no frames.

        :returns: Empty frame string.
        """
        return ""


class _FakeTransportLocator:
    """Transport locator test double."""

    def __init__(self) -> None:
        self.client = httpx.AsyncClient(base_url="http://runner-test")
        self.requested: list[str] = []
        self.closed = False

    def client_for_runner(self, runner_id: str) -> httpx.AsyncClient:
        """Record and return a stable client."""
        self.requested.append(runner_id)
        return self.client

    async def aclose(self) -> None:
        """Close the fake client."""
        self.closed = True
        await self.client.aclose()


class _ConversationStore:
    """Small in-memory conversation store for runner routing tests."""

    def __init__(self, conversations: dict[str, Conversation]) -> None:
        """
        Create the store.

        :param conversations: Conversations keyed by id.
        """
        self._conversations = conversations

    def get_conversation(self, conversation_id: str) -> Conversation | None:
        """
        Return a conversation by id.

        :param conversation_id: Conversation id, e.g.
            ``"conv_test"``.
        :returns: The conversation or ``None``.
        """
        return self._conversations.get(conversation_id)


class _FailOnReadConversationStore:
    """Conversation store that rejects persistence reads."""

    def get_conversation(self, conversation_id: str) -> Conversation | None:
        """Fail because the caller should use its preloaded conversation."""
        raise AssertionError(f"unexpected conversation read for {conversation_id}")


def _conversation(
    conversation_id: str = "conv_test",
    *,
    runner_id: str | None = None,
) -> Conversation:
    """
    Create a real conversation entity.

    :param conversation_id: Conversation id.
    :param runner_id: Optional pinned runner id.
    :returns: A :class:`Conversation`.
    """
    return Conversation(
        id=conversation_id,
        created_at=1,
        updated_at=1,
        root_conversation_id=conversation_id,
        runner_id=runner_id,
    )


def _hello(*, harnesses: list[str], capabilities: list[str] | None = None) -> HelloFrame:
    """
    Build a runner hello frame.

    :param harnesses: Harness kinds advertised by the runner.
    :param capabilities: Capability tokens advertised by the runner.
    :returns: A :class:`HelloFrame`.
    """
    return HelloFrame(
        runner_version="0.1.0-test",
        frame_protocol_version=1,
        harnesses=harnesses,
        envs=["os_sandbox"],
        capabilities=capabilities or [],
    )


def _assert_omnigent_error(
    excinfo: pytest.ExceptionInfo[OmnigentError],
    *,
    code: str,
) -> None:
    """
    Assert a structured Omnigent error code.

    :param excinfo: Captured pytest exception info.
    :param code: Expected :class:`ErrorCode` value.
    :returns: None.
    """
    assert excinfo.value.code == code


def _agent_spec(
    *,
    executor: ExecutorSpec,
    llm: LLMConfig | None = None,
) -> AgentSpec:
    """
    Build a minimal real agent spec for routing tests.

    Syncs ``llm.model`` into ``executor.model`` to match parser
    consolidation behavior.

    :param executor: Executor block under test.
    :param llm: Optional LLM config.
    :returns: Agent spec with real dataclass types.
    """
    if llm is not None and executor.model is None:
        executor.model = llm.model
    return AgentSpec(
        spec_version=1,
        name="routing-test-agent",
        executor=executor,
        llm=llm,
    )


def test_runner_dispatch_harness_reads_explicit_harness() -> None:
    """Explicit harness-backed specs dispatch through the runner."""
    spec = _agent_spec(
        executor=ExecutorSpec(
            type="omnigent",
            config={"harness": "codex"},
        ),
    )

    assert runner_dispatch_harness(spec) == "codex"


def test_runner_dispatch_harness_ignores_unmapped_harness() -> None:
    """Specs with a harness not in the runner module table return None."""
    spec = _agent_spec(
        executor=ExecutorSpec(
            type="omnigent",
            config={"harness": "open-responses"},
        ),
    )

    assert runner_dispatch_harness(spec) is None


@pytest.mark.asyncio
async def test_runner_router_requires_existing_runner_binding() -> None:
    """Dispatch fails when a conversation has not been PATCH-bound."""
    registry = TunnelRegistry()
    registry.register("runner_one", _FakeWebSocket(), _hello(harnesses=["codex"]))
    conversation = _conversation()
    store = _ConversationStore({"conv_test": conversation})
    router = RunnerRouter(registry=registry, conversation_store=store)  # type: ignore[arg-type]
    try:
        with pytest.raises(OmnigentError) as excinfo:
            router.client_for_conversation(conversation_id="conv_test", harness="codex")

        _assert_omnigent_error(excinfo, code=ErrorCode.CONFLICT)
        assert conversation.runner_id is None
    finally:
        await router.aclose()


@pytest.mark.asyncio
async def test_runner_router_wait_for_runner_resolves_when_runner_registers() -> None:
    """The reconnect wait answers False on timeout and True once the runner registers."""
    registry = TunnelRegistry()
    router = RunnerRouter(registry=registry, conversation_store=_ConversationStore({}))  # type: ignore[arg-type]
    try:
        assert await router.wait_for_runner("runner_one", timeout_s=0.05) is False

        waiter = asyncio.create_task(router.wait_for_runner("runner_one", timeout_s=5.0))
        await asyncio.sleep(0)
        registry.register("runner_one", _FakeWebSocket(), _hello(harnesses=["codex"]))

        assert await waiter is True
    finally:
        await router.aclose()


@pytest.mark.asyncio
async def test_runner_router_reports_advertised_capabilities() -> None:
    """Only a connected runner that advertised the token has the capability."""
    registry = TunnelRegistry()
    registry.register(
        "runner_new", _FakeWebSocket(), _hello(harnesses=["codex"], capabilities=["feature_x"])
    )
    registry.register("runner_old", _FakeWebSocket(), _hello(harnesses=["codex"]))
    router = RunnerRouter(registry=registry, conversation_store=_ConversationStore({}))  # type: ignore[arg-type]
    try:
        assert router.runner_has_capability("runner_new", "feature_x") is True
        assert router.runner_has_capability("runner_old", "feature_x") is False
        assert router.runner_has_capability("runner_offline", "feature_x") is False
    finally:
        await router.aclose()


@pytest.mark.asyncio
async def test_runner_router_requires_pinned_runner_to_be_online() -> None:
    """A pinned offline runner fails instead of silently rerouting."""
    registry = TunnelRegistry()
    registry.register("runner_other", _FakeWebSocket(), _hello(harnesses=["codex"]))
    store = _ConversationStore({"conv_test": _conversation(runner_id="runner_missing")})
    router = RunnerRouter(registry=registry, conversation_store=store)  # type: ignore[arg-type]
    try:
        with pytest.raises(OmnigentError) as excinfo:
            router.client_for_conversation(conversation_id="conv_test", harness="codex")

        _assert_omnigent_error(excinfo, code=ErrorCode.RUNNER_UNAVAILABLE)
    finally:
        await router.aclose()


@pytest.mark.asyncio
async def test_local_runner_transport_locator_returns_configured_client() -> None:
    """Env-selected local transports are usable by the router seam."""
    client = httpx.AsyncClient(base_url="http://127.0.0.1:7777")
    locator = LocalRunnerTransportLocator(client)
    assert client.is_closed is False
    try:
        assert locator.client_for_runner("runner_one") is client
        assert locator.client_for_runner("runner_two") is client
    finally:
        await locator.aclose()
    assert client.is_closed is True


@pytest.mark.asyncio
async def test_ws_tunnel_runner_transport_locator_owns_cached_clients_only() -> None:
    """The locator caches per-runner clients without owning live WebSockets."""
    registry = TunnelRegistry()
    websocket_one = _FakeWebSocket()
    websocket_two = _FakeWebSocket()
    session_one = registry.register("runner_one", websocket_one, _hello(harnesses=["codex"]))
    session_two = registry.register("runner_two", websocket_two, _hello(harnesses=["codex"]))
    locator = WSTunnelRunnerTransportLocator(registry)

    client_one = locator.client_for_runner("runner_one")
    try:
        assert locator.client_for_runner("runner_one") is client_one
        client_two = locator.client_for_runner("runner_two")
        assert client_two is not client_one
        assert client_one.is_closed is False
        assert client_two.is_closed is False
    finally:
        await locator.aclose()

    assert client_one.is_closed is True
    assert client_two.is_closed is True
    assert locator._clients == {}
    assert registry.get("runner_one") is session_one
    assert registry.get("runner_two") is session_two
    assert websocket_one.closed is False
    assert websocket_two.closed is False


@pytest.mark.asyncio
async def test_runner_router_uses_pinned_runner_when_multiple_online() -> None:
    """A pinned conversation keeps hard affinity with multiple runners online."""
    registry = TunnelRegistry()
    registry.register("runner_one", _FakeWebSocket(), _hello(harnesses=["codex"]))
    registry.register("runner_two", _FakeWebSocket(), _hello(harnesses=["codex"]))
    store = _ConversationStore({"conv_test": _conversation(runner_id="runner_two")})
    locator = _FakeTransportLocator()
    router = RunnerRouter(
        registry=registry,
        conversation_store=store,  # type: ignore[arg-type]
        transport_locator=locator,
    )
    try:
        routed = router.client_for_conversation(conversation_id="conv_test", harness="codex")

        assert routed.runner_id == "runner_two"
        assert routed.client is locator.client
        assert locator.requested == ["runner_two"]
    finally:
        await router.aclose()

    assert locator.closed is True


@pytest.mark.asyncio
async def test_runner_router_fails_when_no_runner_supports_harness() -> None:
    """A harness capability mismatch fails before dispatching."""
    registry = TunnelRegistry()
    registry.register("runner_one", _FakeWebSocket(), _hello(harnesses=["claude-sdk"]))
    store = _ConversationStore({"conv_test": _conversation(runner_id="runner_one")})
    router = RunnerRouter(registry=registry, conversation_store=store)  # type: ignore[arg-type]
    try:
        with pytest.raises(OmnigentError) as excinfo:
            router.client_for_conversation(conversation_id="conv_test", harness="codex")

        _assert_omnigent_error(excinfo, code=ErrorCode.RUNNER_CAPABILITY_MISMATCH)
    finally:
        await router.aclose()


@pytest.mark.asyncio
async def test_runner_router_resources_require_existing_runner_binding() -> None:
    """Resource access fails instead of lazily pinning an unbound session."""
    registry = TunnelRegistry()
    registry.register("runner_one", _FakeWebSocket(), _hello(harnesses=["codex"]))
    conversation = _conversation()
    store = _ConversationStore({"conv_test": conversation})
    router = RunnerRouter(registry=registry, conversation_store=store)  # type: ignore[arg-type]
    try:
        with pytest.raises(OmnigentError) as excinfo:
            router.client_for_session_resources("conv_test")

        _assert_omnigent_error(excinfo, code=ErrorCode.CONFLICT)
        assert conversation.runner_id is None
    finally:
        await router.aclose()


@pytest.mark.asyncio
async def test_runner_router_resources_reuses_preloaded_conversation() -> None:
    """Resource routing can reuse the row already loaded for authorization."""
    registry = TunnelRegistry()
    registry.register("runner_one", _FakeWebSocket(), _hello(harnesses=["codex"]))
    conversation = _conversation(runner_id="runner_one")
    router = RunnerRouter(
        registry=registry,
        conversation_store=_FailOnReadConversationStore(),  # type: ignore[arg-type]
    )
    try:
        routed = router.client_for_session_resources(
            "conv_test",
            conversation=conversation,
        )

        assert routed.runner_id == "runner_one"
    finally:
        await router.aclose()


@pytest.mark.asyncio
async def test_runner_router_resources_rejects_mismatched_preloaded_conversation() -> None:
    """A preloaded row cannot be used to route a different session id."""
    router = RunnerRouter(
        registry=TunnelRegistry(),
        conversation_store=_FailOnReadConversationStore(),  # type: ignore[arg-type]
    )
    try:
        with pytest.raises(ValueError, match="conversation id mismatch"):
            router.client_for_session_resources(
                "conv_test",
                conversation=_conversation("conv_other"),
            )
    finally:
        await router.aclose()


@pytest.mark.asyncio
async def test_runner_router_existing_conversation_returns_none_when_unpinned() -> None:
    """Non-dispatch routes can distinguish unpinned conversations."""
    registry = TunnelRegistry()
    store = _ConversationStore({"conv_test": _conversation()})
    router = RunnerRouter(registry=registry, conversation_store=store)  # type: ignore[arg-type]
    try:
        assert router.client_for_existing_conversation("conv_test") is None
    finally:
        await router.aclose()
