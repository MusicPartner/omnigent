"""A harness turn that passes a person's messages to an executor, and can wait for that person."""

from __future__ import annotations

import asyncio
from typing import Any

from omnigent.inner.executor import Executor
from omnigent.runtime.harnesses._executor_adapter import ExecutorAdapter
from omnigent.runtime.harnesses._scaffold import PolicyVerdictPayload, TurnContext
from omnigent.server.schemas import (
    CreateResponseRequest,
    ElicitationRequestParams,
    ElicitationResult,
)


class AskingTurn:
    """The harness side of one turn, as the runner reaches it."""

    def __init__(self, executor: Executor, session_key: str) -> None:
        self._taken: asyncio.Queue[bool] = asyncio.Queue()
        self._ctx = TurnContext("resp_1", asyncio.Queue(), asyncio.Event())
        self._waits: asyncio.Task[Any] | None = None
        enqueue = executor.enqueue_session_message

        async def noted(key: str, content: Any) -> bool:
            taken = await enqueue(key, content)
            self._taken.put_nowait(taken)
            return taken

        executor.enqueue_session_message = noted  # type: ignore[method-assign]
        adapter = ExecutorAdapter(executor_factory=lambda: executor, session_key=session_key)
        self._watcher = asyncio.create_task(adapter._watch_injections(self._ctx, executor))

    async def message(self, text: str) -> bool:
        """Send *text*; return whether the running turn took it."""
        self._ctx._push_injection(CreateResponseRequest(model="m", input=text))
        return await asyncio.wait_for(self._taken.get(), 5)

    async def ask(self, how: str) -> None:
        """Wait for a person: at a ``"card"``, or for a ``"policy"`` that asks them."""
        if how == "card":
            params = ElicitationRequestParams(mode="form", message="Run it?")
            wait = self._ctx.elicit("ask", params)
        else:
            wait = self._ctx.evaluate_policy("ask", "PHASE_TOOL_CALL", {})
        self._waits = asyncio.create_task(wait)
        await asyncio.sleep(0)

    async def answer(self) -> None:
        assert self._waits is not None
        self._ctx._complete_elicitation("ask", ElicitationResult(action="accept"))
        self._ctx._complete_policy_evaluation(
            "ask", PolicyVerdictPayload(action="POLICY_ACTION_ALLOW")
        )
        await asyncio.wait_for(self._waits, 5)

    def end(self) -> None:
        self._watcher.cancel()
