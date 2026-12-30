"""Queue parallel approval prompts in the terminal chat instead of refusing the shown one.

Parallel tool calls park several ASKs at once. Upstream's ``begin`` refuses the ASK on screen
when another one starts, so each ASK waits here until the prompt is free.
"""

# ruff: noqa: ARG001

from __future__ import annotations

import functools
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from omnigent._fork.patches import Patch, register

if TYPE_CHECKING:
    import asyncio

_REPL = "omnigent.repl._repl"


def _queued(state: Any) -> dict[str, asyncio.Future[bool]]:
    """The ASKs waiting for the prompt of *state*, by elicitation id."""
    queued: dict[str, asyncio.Future[bool]] = vars(state).setdefault("_fork_queued", {})
    return queued


async def _wait_for_prompt(state: Any, elicitation_id: str | None) -> bool | None:
    """
    Wait until no other ASK holds the prompt.

    :param elicitation_id: Server id of the waiting ASK, e.g. ``"elicit_abc123"``. ``None``
        waits without a way to be settled by another client.
    :returns: ``None`` when the prompt is free, or the verdict (``True`` approve) another
        client gave while this ASK waited.
    """
    import asyncio

    if not state.pending:
        return None
    settled: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
    queued = _queued(state)
    if elicitation_id:
        queued[elicitation_id] = settled
    try:
        while state.pending and not settled.done():
            await asyncio.wait({state._future, settled}, return_when=asyncio.FIRST_COMPLETED)
        return settled.result() if settled.done() else None
    finally:
        if elicitation_id and queued.get(elicitation_id) is settled:
            del queued[elicitation_id]


def _make_prompt(original: Callable[..., Any], module: Any) -> Callable[..., Any]:
    @functools.wraps(original)
    def make(host: Any, fmt: Any, state: Any, *args: Any, **kwargs: Any) -> Any:
        ask: Callable[[Any], Awaitable[bool]] = original(host, fmt, state, *args, **kwargs)

        @functools.wraps(ask)
        async def ask_in_turn(ctx: Any) -> bool:
            if not state.is_pre_approved(ctx.policy_name, ctx.phase):
                settled = await _wait_for_prompt(state, ctx.elicitation_id or None)
                if settled is not None:
                    return settled
            # Upstream looks again: an "always" answer to the ASK ahead covers this one.
            return await ask(ctx)

        return ask_in_turn

    return make


def _resolve_elsewhere(original: Callable[..., bool], module: Any) -> Callable[..., bool]:
    @functools.wraps(original)
    def resolve_elsewhere(self: Any, elicitation_id: str, action: str | None) -> bool:
        queued = _queued(self).get(elicitation_id)
        if queued is None or queued.done():
            return original(self, elicitation_id, action)
        verdict = module._resolved_elsewhere_verdict(action)
        queued.set_result(verdict != module._ApprovalVerdict.REFUSE)
        return True

    return resolve_elsewhere


def _cancel(original: Callable[..., None], module: Any) -> Callable[..., None]:
    @functools.wraps(original)
    def cancel(self: Any) -> None:
        original(self)
        for queued in _queued(self).values():
            if not queued.done():
                queued.set_result(False)

    return cancel


for _attr, _factory, _fingerprint, _reason in (
    (
        "_make_elicitation_prompt",
        _make_prompt,
        "80c6f139f797dfdb",
        "an ASK waits until the prompt is free",
    ),
    (
        "_ApprovalState.resolve_elsewhere",
        _resolve_elsewhere,
        "b2ffa1883537610a",
        "another client's verdict settles a waiting ASK without prompting",
    ),
    (
        "_ApprovalState.cancel",
        _cancel,
        "c0b5ec7156b9f214",
        "teardown refuses every waiting ASK",
    ),
):
    register(Patch(_REPL, _attr, _factory, _fingerprint, _reason))
