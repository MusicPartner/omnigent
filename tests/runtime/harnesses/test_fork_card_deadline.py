"""A card in a chat without a terminal says when its turn ends."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from omnigent._fork import card_deadline, patches, unattended
from omnigent.policies.types import PolicyResult
from omnigent.runtime import session_stream
from omnigent.runtime.harnesses import _scaffold
from omnigent.server import fork_acp_launch_harness
from omnigent.server.routes._sessions import orchestration
from omnigent.server.schemas import ElicitationRequestParams, ElicitationResult
from omnigent.spec.types import PolicyAction

patches.install()

_NOTE = (
    "Without an answer the turn ends, at the latest 3 hours after it began, or 1 hour from now "
    "if that is later."
)
_DAY = 86400.0


def _card(**fields: Any) -> ElicitationRequestParams:
    return ElicitationRequestParams(mode="form", message="Run it?", **fields)


@pytest.fixture(autouse=True)
def limits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_scaffold, "_TURN_ABSOLUTE_TIMEOUT_S", 10800.0)
    monkeypatch.setattr(_scaffold, "_TURN_IDLE_TIMEOUT_S", 3600.0)


async def test_a_card_of_the_worker_says_it() -> None:
    events: asyncio.Queue[Any] = asyncio.Queue()
    ctx = _scaffold.TurnContext("resp_1", events, asyncio.Event())
    asked = asyncio.create_task(ctx.elicit("ask", _card(phase="tool_call")))

    event = await asyncio.wait_for(events.get(), 5)
    ctx._complete_elicitation("ask", ElicitationResult(action="accept"))

    assert event.params.message == f"Run it?\n{_NOTE}"
    assert event.params.phase == "tool_call"
    assert (await asked).action == "accept"


@pytest.mark.parametrize(
    ("ceiling", "idle", "note"),
    [
        (10800.0, 0.0, "Without an answer the turn ends, at the latest 3 hours after it began."),
        (5400.0, 600.0, "1.5 hours after it began, or 10 minutes from now if that is later."),
        # The operator switched the ceiling off.
        (0.0, 3600.0, ""),
    ],
)
def test_the_note_names_the_limits_that_hold(
    monkeypatch: pytest.MonkeyPatch, ceiling: float, idle: float, note: str
) -> None:
    monkeypatch.setattr(_scaffold, "_TURN_ABSOLUTE_TIMEOUT_S", ceiling)
    monkeypatch.setattr(_scaffold, "_TURN_IDLE_TIMEOUT_S", idle)

    said = card_deadline.deadline_note()

    assert said.endswith(note) and bool(said) is bool(note)


@pytest.mark.parametrize(
    ("harness", "phase", "timeout_s", "says_it"),
    [
        *((form, "tool_call", _DAY, True) for form in ("claude-sdk", "codex", "copilot")),
        ("acp:copilot-cli", "tool_call", _DAY, True),
        *(
            (form, "tool_call", _DAY, False)
            for form in ("claude-native", "codex-native", "copilot-native")
        ),
        (None, "tool_call", _DAY, False),
        # This one ends before the turn, and a message that waits has no turn yet.
        ("copilot", "tool_call", 300.0, False),
        ("copilot", "request", _DAY, False),
        # The phase of a terminal's own prompt.
        ("claude-sdk", "pre_tool_use", _DAY, False),
    ],
)
async def test_a_policys_card_says_it_where_the_turn_has_an_end(
    monkeypatch: pytest.MonkeyPatch,
    harness: str | None,
    phase: str,
    timeout_s: float,
    says_it: bool,
) -> None:
    shown: list[str] = []

    async def publish(_request: Any, *, params: Any, **_options: Any) -> None:
        shown.append(params.message)

    monkeypatch.setattr(fork_acp_launch_harness, "session_harness_id", lambda _session: harness)
    card = card_deadline._note_on_server_card(publish, None)
    await card(None, session_id="conv_1", params=_card(phase=phase), timeout_s=timeout_s)

    assert shown == [f"Run it?\n{_NOTE}" if says_it else "Run it?"]


@pytest.mark.parametrize("asker", ["our own tool", "an MCP server"])
@pytest.mark.parametrize(
    ("harness", "says_it"),
    [
        *((form, True) for form in ("claude-sdk", "codex", "copilot", "acp:copilot-cli")),
        *((form, False) for form in ("claude-native", "codex-native", "copilot-native")),
    ],
)
async def test_a_card_that_the_runner_waits_for_says_it(
    monkeypatch: pytest.MonkeyPatch, asker: str, harness: str, says_it: bool
) -> None:
    """A policy or Copilot's Manual mode asks about our tool, and an MCP server asks a question."""
    shown: list[dict[str, Any]] = []
    store = SimpleNamespace(get_conversation=lambda _session: None)
    monkeypatch.setattr(fork_acp_launch_harness, "session_harness_id", lambda _session: harness)
    # Not on orchestration's lazy proxy: the undo would pin the function there for later tests.
    monkeypatch.setattr(session_stream, "publish", lambda _session, event: shown.append(event))
    monkeypatch.setattr(
        orchestration, "_publish_elicitation_request_to_ancestors", lambda *_args: None
    )
    if asker == "our own tool":
        asks = PolicyResult(action=PolicyAction.ASK, reason="Run it?")
        await orchestration._register_policy_elicitation("conv_1", asks, "{}", store)
        assert asks.reason == "Run it?"
    else:
        event = {"elicitation_id": "elicit_1", "params": {"message": "Run it?"}}
        assert not await unattended.refuse_unwatched_question(
            "conv_1", event, store, registers_later=True
        )
        shown.append(event)

    [card] = shown
    assert card["params"]["message"] == (f"Run it?\n{_NOTE}" if says_it else "Run it?")


async def test_a_refused_question_does_not_wait_for_the_note(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A slow lookup of the harness would delay the "no", or give it to the next turn."""
    lookup = Mock(return_value="claude-sdk")
    monkeypatch.setattr(fork_acp_launch_harness, "session_harness_id", lookup)
    monkeypatch.setattr(unattended, "_automatic_mode", lambda _session: "scheduled run")
    monkeypatch.setattr(unattended, "_is_watched", lambda _session: False)
    monkeypatch.setattr(unattended, "_publish_refused_question", Mock())
    monkeypatch.setattr(unattended, "_FORM_ANSWER_DELAYS", ())
    event = {"elicitation_id": "elicit_1", "params": {"message": "Run it?"}}

    assert await unattended.refuse_unwatched_question(
        "conv_1", event, Mock(), registers_later=True
    )
    await asyncio.gather(*unattended._card_watchers)

    lookup.assert_not_called()


def test_a_retry_still_finds_its_open_card() -> None:
    digest = orchestration._harness_elicitation_request_fingerprint
    card = _card(phase="tool_call")

    assert digest(card_deadline._noted(card)) == digest(card)
    assert digest(card) != digest(_card(phase="tool_result"))


async def test_a_card_is_shown_when_the_form_is_not_known(monkeypatch: pytest.MonkeyPatch) -> None:
    shown: list[str] = []

    async def publish(_request: Any, *, params: Any, **_options: Any) -> None:
        shown.append(params.message)

    def fails(_session: str) -> str:
        raise RuntimeError("no store")

    monkeypatch.setattr(fork_acp_launch_harness, "session_harness_id", fails)
    card = card_deadline._note_on_server_card(publish, None)
    await card(None, session_id="conv_1", params=_card(phase="tool_call"), timeout_s=_DAY)

    assert shown == ["Run it?"]
