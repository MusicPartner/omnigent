"""Copilot's ``ask_user`` question reaches the web question form (W-207)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

import pytest

from omnigent.inner.copilot_executor import CopilotExecutor
from omnigent.server.schemas import ElicitationRequestParams, ElicitationResult
from tests.inner.test_copilot_executor import _install_fake_copilot, _user

_INVOCATION = {"session_id": "s"}
_REQUEST = {"question": "Which fix?", "choices": ["A", "B"], "allowFreeform": True}
_FORM_SCHEMA = {
    "type": "object",
    "properties": {"choice": {"type": "string", "enum": ["Red", "Blue"]}},
}
_ELICITATION_CONTEXT = {
    "session_id": "s",
    "requestId": "r1",
    "message": "Which colour?",
    "requestedSchema": _FORM_SCHEMA,
    "mode": "form",
    "elicitationSource": "gateway",
}


def _executor(
    outcome: dict[str, Any] | str | None,
) -> tuple[CopilotExecutor, list[dict[str, Any]]]:
    """An executor whose question bridge returns *outcome* and records its input."""
    seen: list[dict[str, Any]] = []
    executor = CopilotExecutor()

    async def handler(tool_input: dict[str, Any]) -> dict[str, Any] | str:
        seen.append(tool_input)
        assert outcome is not None
        return outcome

    if outcome is not None:
        executor._ask_question_handler = handler
    return executor, seen


async def test_choice_question_is_shown_as_a_single_select_form() -> None:
    executor, seen = _executor({"answers": {"Which fix?": "B"}})

    response = await executor._sdk.on_user_input_request(_REQUEST, _INVOCATION)

    assert response == {"answer": "B", "wasFreeform": False}
    assert seen == [
        {
            "questions": [
                {
                    "question": "Which fix?",
                    "options": [{"label": "A"}, {"label": "B"}],
                    "multiSelect": False,
                }
            ]
        }
    ]


async def test_an_answer_outside_the_choices_is_freeform() -> None:
    executor, _ = _executor({"answers": {"Which fix?": "neither"}})

    response = await executor._sdk.on_user_input_request(_REQUEST, _INVOCATION)

    assert response == {"answer": "neither", "wasFreeform": True}


async def test_a_dismissed_question_returns_the_reason_to_the_model() -> None:
    executor, _ = _executor("The user dismissed the question without answering.")

    response = await executor._sdk.on_user_input_request(_REQUEST, _INVOCATION)

    # The web shows no answered card for a reply that opens like this.
    assert response["answer"] == "No answer: The user dismissed the question without answering."


@pytest.mark.parametrize(
    "request_",
    [
        {"question": "Free text?", "choices": []},
        {"question": "", "choices": ["A"]},
    ],
)
async def test_a_question_the_form_cannot_show_tells_the_model_to_ask_in_chat(
    request_: dict[str, Any],
) -> None:
    executor, seen = _executor({"answers": {}})

    response = await executor._sdk.on_user_input_request(request_, _INVOCATION)

    assert "normal chat message" in str(response["answer"])
    assert seen == []


@pytest.mark.parametrize(
    ("result", "answer"),
    [
        ({"action": "accept", "content": {"Free text?": "do it"}}, "do it"),
        ({"action": "decline"}, "No answer: The user dismissed the question"),
        ({"action": "cancel"}, "No answer: The user could not be asked"),
        ({"action": "accept"}, "normal chat message"),
    ],
    ids=["typed", "dismissed", "no-turn", "client-without-the-form"],
)
async def test_a_question_without_choices_gets_a_text_card(
    result: dict[str, Any], answer: str
) -> None:
    seen: list[ElicitationRequestParams] = []

    async def form(elicitation_id: str, params: ElicitationRequestParams) -> ElicitationResult:
        seen.append(params)
        return ElicitationResult(**result)

    executor, choices_form = _executor({"answers": {}})
    executor._form_elicitation_handler = form

    response = await executor._sdk.on_user_input_request(
        {"question": "Free text?", "choices": []}, _INVOCATION
    )

    assert answer in str(response["answer"])
    assert choices_form == []
    (params,) = seen
    assert params.phase == "pre_tool_use"
    (question,) = params.model_dump()["ask_user_question"]["questions"]
    assert question["question"] == "Free text?" and question["options"] == []


async def test_without_a_bridge_the_model_is_told_to_ask_in_chat() -> None:
    executor, _ = _executor(None)

    response = await executor._sdk.on_user_input_request(_REQUEST, _INVOCATION)

    assert "normal chat message" in str(response["answer"])


@pytest.mark.parametrize("bridged", [True, False])
async def test_the_bridge_is_installed_on_sdk2_interaction_options(
    monkeypatch: pytest.MonkeyPatch, bridged: bool
) -> None:
    """SDK 2 takes the question handler under ``interaction`` and not as a top-level key."""
    state = _install_fake_copilot(monkeypatch, [[]])
    executor = CopilotExecutor(github_token="fixture-token")
    if bridged:
        executor._ask_question_handler = _ask_user_handler
    _ = [event async for event in executor.run_turn([_user("hi")], [], "")]
    (create_kwargs,) = state["create_kwargs"]
    handler = create_kwargs["interaction"]["on_user_input_request"]
    assert (handler is not None) is bridged
    assert "on_user_input_request" not in create_kwargs
    await executor.close()


@pytest.mark.parametrize("form_bridged", [True, False])
async def test_the_session_pins_legacy_ask_user_and_advertises_elicitation_only_when_bridged(
    monkeypatch: pytest.MonkeyPatch, form_bridged: bool
) -> None:
    """Elicitation is advertised only with a form bridge; the built-in ask_user stays legacy."""
    state = _install_fake_copilot(monkeypatch, [[]])
    executor = CopilotExecutor(github_token="fixture-token")
    if form_bridged:
        executor._form_elicitation_handler = _form_handler({"action": "cancel"})
    _ = [event async for event in executor.run_turn([_user("hi")], [], "")]
    (create_kwargs,) = state["create_kwargs"]
    interaction = create_kwargs["interaction"]
    assert interaction["ask_user_variant"] == "legacy"
    assert (interaction["on_elicitation_request"] is not None) is form_bridged
    await executor.close()


async def test_an_mcp_form_elicitation_is_shown_as_the_form() -> None:
    """A server's ask_user form reaches the web form and its accepted content goes back."""
    seen: list[tuple[str, ElicitationRequestParams]] = []

    async def handler(elicitation_id: str, params: ElicitationRequestParams) -> ElicitationResult:
        seen.append((elicitation_id, params))
        return ElicitationResult(action="accept", content={"choice": "Blue"})

    executor = CopilotExecutor()
    executor._form_elicitation_handler = handler

    response = await executor._sdk.on_elicitation_request(_ELICITATION_CONTEXT)

    assert response == {"action": "accept", "content": {"choice": "Blue"}}
    ((elicitation_id, params),) = seen
    assert elicitation_id.startswith("elicit_copilot_")
    assert params.mode == "form"
    assert params.message == "Which colour?"
    assert params.requestedSchema == _FORM_SCHEMA
    # The MCP server that asked travels with the form.
    assert params.model_extra == {"elicitationSource": "gateway"}


async def test_a_url_elicitation_is_declined_without_showing_a_form() -> None:
    executor = CopilotExecutor()
    executor._form_elicitation_handler = _form_handler({"action": "accept"})

    response = await executor._sdk.on_elicitation_request({**_ELICITATION_CONTEXT, "mode": "url"})

    assert response == {"action": "decline"}


async def test_an_elicitation_with_no_form_bridge_or_a_failing_form_is_cancelled() -> None:
    async def failing(elicitation_id: str, params: ElicitationRequestParams) -> ElicitationResult:
        raise RuntimeError("form channel closed")

    unbridged = CopilotExecutor()
    failing_form = CopilotExecutor()
    failing_form._form_elicitation_handler = failing

    assert await unbridged._sdk.on_elicitation_request(_ELICITATION_CONTEXT) == {
        "action": "cancel"
    }
    assert await failing_form._sdk.on_elicitation_request(_ELICITATION_CONTEXT) == {
        "action": "cancel"
    }


def _form_handler(result: dict[str, Any]) -> Callable[..., Awaitable[ElicitationResult]]:
    async def handler(elicitation_id: str, params: ElicitationRequestParams) -> ElicitationResult:
        return ElicitationResult(**result)

    return handler


async def _ask_user_handler(tool_input: dict[str, Any]) -> dict[str, Any] | str:
    return {"answers": {}}
