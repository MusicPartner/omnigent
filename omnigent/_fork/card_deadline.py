"""A card in a chat without a terminal says when its turn ends, answered or not.

The turn of Claude, Codex, Copilot and every other agent without a terminal has a ceiling, which
an open card does not hold up. A terminal has none: its card waits as long as the policy says.
"""

from __future__ import annotations

import dataclasses
import functools
import logging
from collections.abc import Callable, Mapping
from typing import Any

from omnigent._fork.patches import Patch, register

_logger = logging.getLogger(__name__)
_IN_A_TURN = ("tool_call", "tool_result", "llm_request", "llm_response")


def _span(seconds: float) -> str:
    count, unit = (seconds / 3600, "hour") if seconds >= 3600 else (seconds / 60, "minute")
    return f"{count:.3g} {unit}{'' if count == 1 else 's'}"


def deadline_note() -> str:
    """What the card says, empty when the turn has no ceiling."""
    from omnigent.runtime.harnesses import _scaffold

    ceiling, idle = _scaffold._TURN_ABSOLUTE_TIMEOUT_S, _scaffold._TURN_IDLE_TIMEOUT_S
    if ceiling <= 0:
        return ""
    # The card itself counts as progress, which moves the ceiling this far from now. A card for a
    # tool of Omnigent's own does not count as waiting for a person: that turn ends then already.
    later = f", or {_span(idle)} from now if that is later" if idle > 0 else ""
    return (
        f"Without an answer the turn ends, at the latest {_span(ceiling)} after it began{later}."
    )


def _with_note(message: str) -> str:
    note = deadline_note()
    return f"{message}\n{note}" if note else message


def _noted(params: Any) -> Any:
    return params.model_copy(update={"message": _with_note(params.message)})


def _note_on_worker_card(original: Callable[..., Any], _module: object) -> Callable[..., Any]:
    @functools.wraps(original)
    async def elicit(self: Any, elicitation_id: str, params: Any) -> Any:
        return await original(self, elicitation_id, _noted(params))

    return elicit


async def _has_no_terminal(session_id: str) -> bool:
    import asyncio

    from omnigent.harness_aliases import is_native_harness
    from omnigent.server.fork_acp_launch_harness import session_harness_id

    try:
        harness = await asyncio.to_thread(session_harness_id, session_id)
    except Exception:
        _logger.warning("A card does not say when its turn ends", exc_info=True)
        return False
    return harness is not None and not is_native_harness(harness)


def _note_on_server_card(original: Callable[..., Any], _module: object) -> Callable[..., Any]:
    """The cards of policies, which the server shows while the worker's turn waits."""

    @functools.wraps(original)
    async def wait(request: Any, *, params: Any, timeout_s: float, **kwargs: Any) -> Any:
        from omnigent.runtime.harnesses import _scaffold

        # The cards of a terminal's own prompts have other phases, and a message that waits for
        # approval has no turn yet. A card that ends before the turn has a limit of its own.
        in_a_turn = params.phase in _IN_A_TURN and timeout_s > _scaffold._TURN_ABSOLUTE_TIMEOUT_S
        if in_a_turn and await _has_no_terminal(kwargs["session_id"]):
            params = _noted(params)
        return await original(request, params=params, timeout_s=timeout_s, **kwargs)

    return wait


def _note_on_own_tool_card(original: Callable[..., Any], _module: object) -> Callable[..., Any]:
    """The cards of policies about Omnigent's own tools, for which the runner waits."""

    @functools.wraps(original)
    async def register_card(session_id: str, result: Any, *args: Any, **kwargs: Any) -> str:
        if await _has_no_terminal(session_id):
            reason = _with_note(result.reason or "Approval required")
            result = dataclasses.replace(result, reason=reason)
        return await original(session_id, result, *args, **kwargs)

    return register_card


async def note_question(session_id: str, event: Mapping[str, Any]) -> None:
    """Put the note on the question of an MCP server that Omnigent runs."""
    params = event.get("params")
    if isinstance(params, dict) and await _has_no_terminal(session_id):
        params["message"] = _with_note(str(params.get("message") or ""))


def _same_card_with_note(original: Callable[..., Any], _module: object) -> Callable[..., Any]:
    """A retry finds its open card by the text the policy gave, which has no note."""

    @functools.wraps(original)
    def fingerprint(params: Any) -> str:
        message = params.message.removesuffix(f"\n{deadline_note()}")
        return original(params.model_copy(update={"message": message}))

    return fingerprint


register(
    Patch(
        "omnigent.runtime.harnesses._scaffold",
        "TurnContext.elicit",
        _note_on_worker_card,
        "7863bde387c5724d",
        "a card says when its turn ends without an answer",
        layer=1,
    )
)
register(
    Patch(
        "omnigent.server.routes._sessions.orchestration",
        "_publish_and_wait_for_harness_elicitation",
        _note_on_server_card,
        "e21e9f3aad4e4510",
        "a policy's card says when its turn ends without an answer",
        layer=1,
    )
)
register(
    Patch(
        "omnigent.server.routes._sessions.orchestration",
        "_register_policy_elicitation",
        _note_on_own_tool_card,
        "8b7b782eadc10a54",
        "a policy's card about our own tool says when its turn ends without an answer",
    )
)
register(
    Patch(
        "omnigent.server.routes._sessions.orchestration",
        "_harness_elicitation_request_fingerprint",
        _same_card_with_note,
        "9ceabca57193a12e",
        "a retry joins the open card although the card says when its turn ends",
        layer=1,
    )
)
