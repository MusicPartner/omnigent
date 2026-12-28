"""End the open questions of a turn together with the harness that asked them.

A policy that asks a person waits for up to a day. When the harness dies meanwhile (Codex is ended
when a program ends its tool check, and any command line tool can crash), its answer has no use,
but the runner held the session's next messages back until somebody gave it. The harness itself
takes no verdict after its event stream has closed, so nothing is lost by ending the wait there:

* The runner ends its policy checks when the event stream of their turn closes. The server closes
  the card when the runner has not asked again for half a minute.
* A turn that failed closes the cards that the harness process asked for.
* An ACP agent that died while it asked ends its turn at once.

The approval of one of Omnigent's own tools still waits: such a call may outlive its turn.
"""

from __future__ import annotations

import contextlib
import functools
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any

from omnigent._fork.patches import Patch, register

if TYPE_CHECKING:
    import asyncio

_logger = logging.getLogger(__name__)

# How long a check may go on after its turn: most need no person and are just being answered.
_GRACE_S = 2.0

# Done when the event stream closes in which this task, or the one that started it, runs.
_stream_end: ContextVar[asyncio.Future[None] | None] = ContextVar(
    "harness_stream_end", default=None
)


async def _until(end: asyncio.Future[Any], work: Coroutine[Any, Any, None], grace: float) -> bool:
    """Run *work*, but only for *grace* seconds after *end*; whether it finished."""
    import asyncio

    task = asyncio.ensure_future(work)
    try:
        await asyncio.wait({task, end}, return_when=asyncio.FIRST_COMPLETED)
        if not task.done() and grace:
            await asyncio.wait({task}, timeout=grace)
        if task.done():
            task.result()
            return True
        return False
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def _mark_the_end(_none: None, module: Any) -> Callable[..., Any]:
    @contextlib.asynccontextmanager
    async def stream(self: Any, *args: Any, **options: Any) -> AsyncIterator[Any]:
        import asyncio

        end = asyncio.get_running_loop().create_future()
        _stream_end.set(end)
        try:
            async with module.httpx.AsyncClient.stream(self, *args, **options) as response:
                yield response
        finally:
            end.set_result(None)

    return stream


def _end_the_check(
    original: Callable[..., Coroutine[Any, Any, None]], _module: Any
) -> Callable[..., Awaitable[None]]:
    @functools.wraps(original)
    async def _evaluate_policy_via_omnigent(**options: Any) -> None:
        end = _stream_end.get()
        if end is None:
            await original(**options)
            return
        report = options.get("on_delivery_failure")

        async def unless_ended(conversation_id: str) -> None:
            # The report stops the turn, which has ended by itself and waits for this check.
            if report is not None and not end.done():
                await report(conversation_id)

        options["on_delivery_failure"] = unless_ended
        if not await _until(end, original(**options), _GRACE_S):
            _logger.info(
                "Policy check %s ended without an answer: the harness that asked has ended",
                options["evaluation_id"],
                extra={"session_id": options["conversation_id"]},
            )

    return _evaluate_policy_via_omnigent


def _close_the_cards(
    original: Callable[..., Awaitable[None]], _module: Any
) -> Callable[..., Awaitable[None]]:
    @functools.wraps(original)
    async def run_turn(self: Any, request: Any, ctx: Any) -> None:
        try:
            await original(self, request, ctx)
        except Exception:
            import asyncio

            ctx._cancel_pending()
            # Each question reports its own end, which must go out before the end of the turn.
            await asyncio.sleep(0)
            raise

    return run_turn


def _notice_a_dead_agent(
    original: Callable[..., Coroutine[Any, Any, None]], _module: Any
) -> Callable[..., Awaitable[None]]:
    @functools.wraps(original)
    async def _respond_to_agent_request(self: Any, request: dict[str, Any]) -> None:
        reader = getattr(self, "_reader_task", None)
        if reader is None:
            await original(self, request)
        else:  # The turn finds its prompt failed when the reader has ended.
            await _until(reader, original(self, request), 0)

    return _respond_to_agent_request


register(
    Patch(
        "omnigent.runtime.harnesses.process_manager",
        "_HarnessHttpClient.stream",
        _mark_the_end,
        None,
        "tell the policy checks of a turn when its event stream closes",
        create=True,
    )
)
for _module, _attr, _factory, _fingerprint, _reason, _layer in (
    (
        "omnigent.runner.policy_proxy",
        "_evaluate_policy_via_omnigent",
        _end_the_check,
        "36a6b2652a1d769d",
        "hold no message back for a policy question whose harness has ended",
        0,
    ),
    (
        "omnigent.runtime.harnesses._executor_adapter",
        "ExecutorAdapter.run_turn",
        _close_the_cards,
        "a0bce52aac9772c2",
        "close the cards of a turn that failed while it asked",
        0,
    ),
    (
        "omnigent.inner.acp_executor",
        "AcpExecutor._respond_to_agent_request",
        _notice_a_dead_agent,
        "feee0e85d4630b9e",
        "end the turn of an ACP agent that died while it asked",
        1,
    ),
):
    register(Patch(_module, _attr, _factory, _fingerprint, _reason, layer=_layer))
