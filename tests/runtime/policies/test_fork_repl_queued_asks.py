"""Fork tests: the REPL queues parallel approval prompts instead of refusing one."""

from __future__ import annotations

import asyncio

import pytest

from tests.runtime.policies.test_sdk_elicitation_wiring import (
    _FakeFmt,
    _FakeHost,
    _load_repl_module,
    _make_ctx,
)


@pytest.mark.asyncio
async def test_repl_hook_queues_parallel_asks_without_refusing_the_first() -> None:
    """Parallel tool calls park two ASKs: the second waits instead of refusing the first."""
    repl_mod = _load_repl_module()
    host = _FakeHost()
    state = repl_mod._ApprovalState()
    prompt_fn = repl_mod._make_elicitation_prompt(host, _FakeFmt(), state)
    first = asyncio.create_task(prompt_fn(_make_ctx(elicitation_id="first")))
    await asyncio.sleep(0)
    rendered = len(host.outputs)
    second = asyncio.create_task(prompt_fn(_make_ctx(elicitation_id="second")))
    await asyncio.sleep(0)

    assert not first.done()
    assert len(host.outputs) == rendered, "the queued ASK must not render over the shown one"
    state.resolve_verdict(repl_mod._ApprovalVerdict.APPROVE_ONCE)
    assert await first is True
    for _ in range(5):
        await asyncio.sleep(0)
    assert state.pending is True and len(host.outputs) > rendered
    state.resolve_verdict(repl_mod._ApprovalVerdict.REFUSE)
    assert await second is False


@pytest.mark.asyncio
@pytest.mark.parametrize(("action", "approved"), [("accept", True), ("decline", False)])
async def test_repl_hook_queued_ask_settled_elsewhere_never_prompts(
    action: str, approved: bool
) -> None:
    """Another client answering a queued ASK settles it; the shown ASK keeps the prompt."""
    repl_mod = _load_repl_module()
    host = _FakeHost()
    state = repl_mod._ApprovalState()
    prompt_fn = repl_mod._make_elicitation_prompt(host, _FakeFmt(), state)
    shown = asyncio.create_task(prompt_fn(_make_ctx(elicitation_id="shown")))
    await asyncio.sleep(0)
    rendered = len(host.outputs)
    queued = asyncio.create_task(prompt_fn(_make_ctx(elicitation_id="queued")))
    await asyncio.sleep(0)

    assert state.resolve_elsewhere("queued", action) is True
    assert await queued is approved
    assert len(host.outputs) == rendered
    assert state.pending is True and not shown.done()
    state.cancel()
    assert await shown is False


@pytest.mark.asyncio
async def test_repl_cancel_refuses_queued_asks() -> None:
    """Teardown refuses every waiting ASK fail-closed, not only the one on screen."""
    repl_mod = _load_repl_module()
    state = repl_mod._ApprovalState()
    prompt_fn = repl_mod._make_elicitation_prompt(_FakeHost(), _FakeFmt(), state)
    shown = asyncio.create_task(prompt_fn(_make_ctx(elicitation_id="shown")))
    await asyncio.sleep(0)
    queued = asyncio.create_task(prompt_fn(_make_ctx(elicitation_id="queued")))
    await asyncio.sleep(0)

    state.cancel()

    assert await shown is False
    assert await queued is False
    assert state.pending is False
