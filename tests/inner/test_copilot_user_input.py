"""Copilot's ``ask_user`` question reaches the web question form (W-207)."""

from __future__ import annotations

from typing import Any

import pytest

from omnigent.inner.copilot_executor import CopilotExecutor
from tests.inner.test_copilot_executor import _install_fake_copilot, _user

_INVOCATION = {"session_id": "s"}
_REQUEST = {"question": "Which fix?", "choices": ["A", "B"], "allowFreeform": True}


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

    response = await executor._on_user_input_request(_REQUEST, _INVOCATION)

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

    response = await executor._on_user_input_request(_REQUEST, _INVOCATION)

    assert response == {"answer": "neither", "wasFreeform": True}


async def test_a_dismissed_question_returns_the_reason_to_the_model() -> None:
    executor, _ = _executor("The user dismissed the question without answering.")

    response = await executor._on_user_input_request(_REQUEST, _INVOCATION)

    assert response["answer"] == "The user dismissed the question without answering."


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

    response = await executor._on_user_input_request(request_, _INVOCATION)

    assert "normal chat message" in str(response["answer"])
    assert seen == []


async def test_without_a_bridge_the_model_is_told_to_ask_in_chat() -> None:
    executor, _ = _executor(None)

    response = await executor._on_user_input_request(_REQUEST, _INVOCATION)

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


async def _ask_user_handler(tool_input: dict[str, Any]) -> dict[str, Any] | str:
    return {"answers": {}}
