"""A Copilot CLI (ACP) turn whose model call failed ends as failed, with Copilot's reason.

Without a subscription the CLI reports a failed model call only as reply text and ends the
prompt with ``end_turn``. A client that names ``session.error`` in its ``initialize``
capabilities also gets that event, before the prompt's response.
"""

from __future__ import annotations

import dataclasses
import functools
from collections.abc import AsyncGenerator, Awaitable, Callable
from types import ModuleType
from typing import Any

from omnigent._fork.copilot_acp_live_mcp import MCP_EVENTS, LiveServers
from omnigent._fork.patches import Patch, register

_EXECUTOR = "omnigent.inner.acp_executor"
_VENDOR = "github.com/copilot"
_ERROR_EVENT = "session.error"


def session_event(message: dict[str, Any]) -> tuple[str, dict[str, Any]] | None:
    """The kind and data of the CLI's own event about its main agent, if *message* is one."""
    if str(message.get("method")).removeprefix("_") != f"{_VENDOR}/sessionEvent":
        return None
    params = message.get("params") or {}
    # A sub-agent's failure is a result its parent goes on from.
    return None if params.get("agentId") else (str(params.get("type")), params.get("data") or {})


def _initialize(original: Callable[..., None], module: ModuleType) -> Callable[..., None]:
    from omnigent.inner.copilot_cli_agent import drives_copilot_cli

    class MessageQueue(module.asyncio.Queue):
        """Keeps what the CLI's events say; the executor itself drops vendor notifications."""

        def __init__(self) -> None:
            super().__init__()
            self.error: str | None = None
            self.servers = LiveServers()

        def _put(self, item: dict[str, Any]) -> None:
            kind, data = session_event(item) or ("", {})
            if kind in MCP_EVENTS:
                # Not kept: a reader can put back what it took, and an old state would count again.
                if self.servers.take(kind, data):
                    super()._put(self.servers.startup_update())
                return
            super()._put(item)
            if kind == _ERROR_EVENT:
                self.error = str(data.get("message") or "GitHub Copilot reported an error.")

    @functools.wraps(original)
    def init(self: Any, *args: Any, **kwargs: Any) -> None:
        original(self, *args, **kwargs)
        if drives_copilot_cli(self):
            self._queue = MessageQueue()

    return init


def _rpc(
    original: Callable[..., Awaitable[dict[str, Any]]], _module: ModuleType
) -> Callable[..., Awaitable[dict[str, Any]]]:
    from omnigent.inner.copilot_cli_agent import drives_copilot_cli

    @functools.wraps(original)
    async def rpc(
        self: Any, method: str, params: dict[str, Any], *args: Any, **kwargs: Any
    ) -> dict[str, Any]:
        if method == "initialize" and drives_copilot_cli(self):
            self._queue.servers.forget()
            meta = {_VENDOR: {"events": [_ERROR_EVENT, *MCP_EVENTS]}}
            capabilities = {**params["clientCapabilities"], "_meta": meta}
            params = {**params, "clientCapabilities": capabilities}
        return await original(self, method, params, *args, **kwargs)

    return rpc


def _run_turn(
    original: Callable[..., AsyncGenerator[Any, None]], module: ModuleType
) -> Callable[..., AsyncGenerator[Any, None]]:
    from omnigent.inner.copilot_cli_agent import drives_copilot_cli

    @functools.wraps(original)
    async def run_turn(self: Any, *args: Any, **kwargs: Any) -> AsyncGenerator[Any, None]:
        from omnigent._fork.copilot_routes import STORED_TOKEN_ATTR
        from omnigent.onboarding.copilot_refused_token import explain_refusal, note_accepted

        copilot = drives_copilot_cli(self)
        if copilot:
            self._queue.error = None
        turn = original(self, *args, **kwargs)
        try:
            async for event in turn:
                if copilot and self._queue.error and isinstance(event, module.TurnComplete):
                    # The CLI and its session still work: the next turn goes on in them.
                    event = module.ExecutorError(
                        message=self._queue.error,
                        retryable=True,
                        usage=event.usage,
                        preserve_session=True,
                    )
                # Without a mark the agent signs in with something else, or uses a connection.
                mark = getattr(self, STORED_TOKEN_ATTR, None) if copilot else None
                if isinstance(event, module.ExecutorError):
                    event = dataclasses.replace(
                        event, message=explain_refusal(event.message, mark)
                    )
                elif isinstance(event, module.TurnComplete):
                    note_accepted(mark)
                yield event
        finally:
            await turn.aclose()

    return run_turn


for _attr, _factory, _fingerprint, _why in (
    (
        "AcpExecutor.__init__",
        _initialize,
        "4b9ef169bfd98fb2",
        "see the error events of the Copilot CLI",
    ),
    ("AcpExecutor._rpc", _rpc, "4924dcf44392ede3", "ask the Copilot CLI for its error events"),
    (
        "AcpExecutor.run_turn",
        _run_turn,
        "fe78cd5a7807d006",
        "fail a Copilot CLI turn that ended after an error event",
    ),
):
    register(Patch(_EXECUTOR, _attr, _factory, _fingerprint, _why, layer=1))
