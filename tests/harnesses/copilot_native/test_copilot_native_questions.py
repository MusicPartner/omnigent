"""What the question card shows for native Copilot's ``ask_user``, and what the model gets back.

The argument shapes are the two tool schemas of Copilot CLI 1.0.129. The hook around them is
covered in ``test_copilot_native_approvals.py``.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import Mock

import pytest

from omnigent._fork import copilot_native_questions

_ANSWER_PREFIX = "The user answered this question in Omnigent. This is the answer, not a refusal: "


@pytest.fixture
def post() -> Mock:
    """The relay's way to the web: gets the card, returns what the person did."""
    return Mock(return_value=None)


def _ask(post: Mock, arguments: object) -> str:
    """Ask and return what the model reads; the terminal's own form never opens."""
    output = copilot_native_questions.ask_person(arguments, post)
    reason = output.pop("permissionDecisionReason")
    assert output == {"permissionDecision": "deny"}
    assert isinstance(reason, str)
    return reason


def _form(**fields: dict[str, Any]) -> dict[str, Any]:
    return {
        "message": "Set it up",
        "requestedSchema": {"type": "object", "properties": fields, "required": list(fields)},
    }


def _card(text: str, *labels: str, **changes: object) -> dict[str, Any]:
    options = [{"label": label} for label in labels]
    return {"question": text, "options": options, "multiSelect": False, **changes}


@pytest.mark.parametrize(
    ("arguments", "card", "submitted", "answer"),
    [
        pytest.param(
            {"question": "Which fix?", "choices": ["A", "B"]},
            _card("Which fix?", "A", "B"),
            "B",
            "B",
            id="older-shape-choice",
        ),
        pytest.param(
            {"question": "Which fix?", "choices": ["A", "B"]},
            _card("Which fix?", "A", "B"),
            "neither",
            "neither",
            id="older-shape-text-beside-choices",
        ),
        pytest.param(
            {"question": "Welcher Name?"},
            _card("Welcher Name?"),
            "Grüße, 日本語",
            "Grüße, 日本語",
            id="older-shape-text",
        ),
        pytest.param(
            json.dumps({"question": "Which fix?", "choices": ["A"]}),
            _card("Which fix?", "A"),
            "A",
            "A",
            id="arguments-as-text",
        ),
        pytest.param(
            _form(answer={"type": "string", "enum": ["r", "b"], "enumNames": ["Red", "Blue"]}),
            _card("Set it up", "Red", "Blue"),
            "Blue",
            "b",
            id="choice-with-display-names",
        ),
        pytest.param(
            _form(
                answer={
                    "type": "string",
                    "title": "Colour",
                    "description": "Of the button",
                    "oneOf": [{"const": "r", "title": "Red"}, {"const": "b", "title": "Blue"}],
                    "default": "b",
                }
            ),
            _card(
                "Set it up - Colour - Of the button",
                # The card starts with its first choice selected.
                options=[{"label": "Blue", "description": "Default"}, {"label": "Red"}],
            ),
            "Red",
            "r",
            id="labelled-choice-with-default",
        ),
        pytest.param(
            _form(answer={"type": "array", "items": {"type": "string", "enum": ["a", "b"]}}),
            _card("Set it up", "a", "b", multiSelect=True),
            ["b", "my own"],
            ["b", "my own"],
            id="several-choices-and-text",
        ),
        pytest.param(
            _form(answer={"type": "array", "items": {"anyOf": [{"const": "a", "title": "A!"}]}}),
            _card("Set it up", "A!", multiSelect=True),
            ["A!"],
            ["a"],
            id="several-labelled-choices",
        ),
        pytest.param(
            _form(answer={"type": "boolean"}),
            _card("Set it up", "Yes", "No"),
            "No",
            False,
            id="yes-or-no",
        ),
        pytest.param(
            _form(answer={"type": "boolean", "default": False}),
            _card(
                "Set it up",
                options=[{"label": "No", "description": "Default"}, {"label": "Yes"}],
            ),
            "No",
            False,
            id="yes-or-no-with-default-no",
        ),
        pytest.param(
            _form(answer={"type": "integer", "default": 3}),
            _card("Set it up", textInput={"default": "3"}),
            "4",
            "4",
            id="number-with-default",
        ),
    ],
)
def test_an_answer_reaches_the_model(
    post: Mock, arguments: object, card: dict[str, Any], submitted: object, answer: object
) -> None:
    post.return_value = {"action": "accept", "content": {card["question"]: submitted}}
    reason = _ask(post, arguments)
    assert reason == _ANSWER_PREFIX + json.dumps({"answer": answer}, ensure_ascii=False)
    ((body,), _options) = post.call_args
    assert body["ask_user_question"] == {"questions": [card]}


def test_a_form_with_several_fields_keeps_their_names(post: Mock) -> None:
    arguments = _form(name={"type": "string"}, public={"type": "boolean"})
    arguments["requestedSchema"]["properties"]["notes"] = {"type": "string", "title": "Notes"}
    post.return_value = {
        "action": "accept",
        "content": {
            "Set it up - name": "demo",
            "Set it up - public": "Yes",
            "Set it up - Notes": "",
        },
    }
    assert _ask(post, arguments) == _ANSWER_PREFIX + '{"name": "demo", "public": true}'
    ((body,), _options) = post.call_args
    *_, notes = body["ask_user_question"]["questions"]
    # Only this one is optional, so the card must accept it empty.
    assert notes == _card("Set it up - Notes", textInput={"default": ""})


@pytest.mark.parametrize(
    ("field", "options", "submitted"),
    [
        pytest.param(
            {"type": "string", "enum": ["a", "b"]},
            [{"label": "No answer"}, {"label": "a"}, {"label": "b"}],
            "No answer",
            id="choice",
        ),
        pytest.param(
            {"type": "string", "enum": ["a", "b"], "default": "b"},
            [{"label": "b", "description": "Default"}, {"label": "a"}, {"label": "No answer"}],
            "No answer",
            id="choice-with-default",
        ),
        pytest.param(
            {"type": "array", "items": {"enum": ["a"]}},
            [{"label": "No answer"}, {"label": "a"}],
            ["No answer"],
            id="several-choices",
        ),
        pytest.param({"type": "string"}, [], "", id="text"),
    ],
)
def test_an_optional_field_can_stay_empty(
    post: Mock, field: dict[str, Any], options: list[dict[str, str]], submitted: object
) -> None:
    arguments = _form(answer=field)
    arguments["requestedSchema"]["required"] = []
    post.return_value = {"action": "accept", "content": {"Set it up": submitted}}
    reason = _ask(post, arguments)
    assert "left it empty" in reason and "closed" not in reason
    ((body,), _options) = post.call_args
    (question,) = body["ask_user_question"]["questions"]
    assert question["options"] == options


@pytest.mark.parametrize(
    ("result", "reason"),
    [
        pytest.param(None, "Nobody answered this question.", id="nobody-or-server-away"),
        pytest.param({"action": "decline"}, "The user closed this question", id="dismissed"),
        pytest.param({"action": "cancel"}, "The user closed this question", id="cancelled"),
        pytest.param({"action": "accept"}, "The user closed this question", id="no-content"),
        pytest.param(
            {"action": "accept", "content": {"Which fix?": ""}},
            "The user closed this question",
            id="empty-answer",
        ),
    ],
)
def test_without_an_answer_the_model_is_told_to_go_on(
    post: Mock, result: dict[str, Any] | None, reason: str
) -> None:
    post.return_value = result
    told = _ask(post, {"question": "Which fix?", "choices": ["A"]})
    assert told.startswith(reason) and "sensible default" in told


@pytest.mark.parametrize(
    "arguments",
    [
        None,
        "free text",
        {},
        {"question": ""},
        {"question": "Which?", "choices": 1},
        {"message": "Which?", "requestedSchema": None},
        {"message": "Which?", "requestedSchema": {"properties": {}}},
        _form(a={"type": "string", "title": "Same"}, b={"type": "string", "title": "Same"}),
        _form(a={"type": "array"}),
        _form(a="string"),
    ],
)
def test_a_question_the_card_cannot_show_goes_into_the_reply(
    post: Mock, arguments: object
) -> None:
    assert "Ask it in your reply" in _ask(post, arguments)
    post.assert_not_called()
