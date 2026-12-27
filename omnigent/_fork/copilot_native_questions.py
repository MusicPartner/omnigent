"""Native Copilot's ``ask_user`` tool, answered on the web's question card.

A hook cannot fill in Copilot's own form, but the reason of its ``deny`` reaches the model as
the tool's result. So the answer goes back as that reason, and the terminal shows no form.
"""

from __future__ import annotations

import json
import secrets
from collections.abc import Callable
from typing import Any, NamedTuple

ASK_USER_TOOL = "ask_user"
# The card takes no empty choice, so an optional one gets this row.
_NO_ANSWER = "No answer"
_ANSWERED = "The user answered this question in Omnigent. This is the answer, not a refusal: "
_GO_ON = (
    " Nothing was chosen or refused. Go on with a sensible default and say which one, or ask in "
    "your reply and end the turn."
)
_DISMISSED = "The user closed this question without an answer." + _GO_ON
_LEFT_EMPTY = (
    "The user answered this question in Omnigent and left it empty, as it allows. This is the "
    "answer, not a refusal."
)
_NOBODY = "Nobody answered this question." + _GO_ON
_NOT_SHOWN = "This question cannot be shown as a form. Ask it in your reply and end the turn."


class _Field(NamedTuple):
    name: str
    question: dict[str, Any]
    # What Copilot expects for each label on the card.
    values: dict[str, object]
    required: bool


def ask_person(
    arguments: object, ask: Callable[[dict[str, Any]], dict[str, Any] | None]
) -> dict[str, Any]:
    """Show one ``ask_user`` call as a card and return the hook's answer for it.

    :param ask: Shows a card and returns what the person did, ``None`` when nobody answered.
    """
    try:
        fields = _fields(arguments)
    except (AttributeError, KeyError, TypeError, ValueError):
        return _tell(_NOT_SHOWN)
    result = ask(
        {
            "elicitation_id": f"elicit_copilot_question_{secrets.token_hex(16)}",
            "agent": "GitHub Copilot",
            "operation_type": "question",
            "message": "GitHub Copilot is asking a question",
            "policy_name": "copilot_native_ask_question",
            "ask_user_question": {"questions": [field.question for field in fields]},
        }
    )
    if result is None:
        return _tell(_NOBODY)
    content = result.get("content")
    if result.get("action") != "accept" or not isinstance(content, dict):
        return _tell(_DISMISSED)
    answers = {}
    for name, question, values, _required in fields:
        answer = content.get(question["question"])
        if isinstance(answer, list):
            answer = [value for label in answer if (value := values.get(label, label)) is not None]
        elif isinstance(answer, str):
            answer = values.get(answer, answer)
        if answer not in (None, "", []):
            answers[name] = answer
    if answers:
        return _tell(_ANSWERED + json.dumps(answers, ensure_ascii=False))
    return _tell(_DISMISSED if any(field.required for field in fields) else _LEFT_EMPTY)


def _tell(reason: str) -> dict[str, Any]:
    return {"permissionDecision": "deny", "permissionDecisionReason": reason}


def _fields(arguments: object) -> list[_Field]:
    """Translate the tool's arguments; raise when the card cannot show them.

    Copilot offers one of two shapes per session: ``{message, requestedSchema}`` or the older
    ``{question, choices?}``. Its form takes free text beside every choice, and so does the card.
    """
    from omnigent.native.native_policy_hook import decode_json_object_arguments

    arguments = decode_json_object_arguments(arguments)
    if not isinstance(arguments, dict):
        raise TypeError("no arguments")
    properties: dict[str, Any]
    if "requestedSchema" in arguments:
        message = arguments["message"]
        schema: Any = decode_json_object_arguments(arguments["requestedSchema"])
        properties, required = schema["properties"], schema.get("required") or ()
    else:
        message = arguments["question"]
        properties = {"answer": {"type": "string", "enum": arguments.get("choices") or []}}
        required = ("answer",)
    fields = []
    for name, field in properties.items():
        title = field.get("title") or (name if len(properties) > 1 else None)
        values = _values(field)
        default = field.get("default")
        defaults = default if isinstance(default, list) else [default]
        # The card starts with its first choice selected.
        options = [
            {"label": label, "description": "Default"}
            for label, value in values.items()
            if value in defaults
        ]
        chosen = len(options)
        options += [{"label": label} for label, value in values.items() if value not in defaults]
        if values and name not in required:
            options.insert(len(options) if chosen else 0, {"label": _NO_ANSWER})
            values = {_NO_ANSWER: None, **values}
        question: dict[str, Any] = {
            "question": " - ".join(filter(None, (message, title, field.get("description")))),
            "options": options,
            "multiSelect": field.get("type") == "array",
        }
        if not values and (default is not None or name not in required):
            # Unlike the card's plain text row, this one may stay empty.
            question["textInput"] = {"default": "" if default is None else str(default)}
        fields.append(_Field(name, question, values, name in required))
    # The card keys its answers by the question's text.
    if not fields or len({field.question["question"] for field in fields} - {""}) < len(fields):
        raise ValueError("no question, or two that look the same")
    return fields


def _values(field: dict[str, Any]) -> dict[str, object]:
    """Return the value behind each label of *field*; empty for free text and numbers."""
    if field.get("type") == "boolean":
        return {"Yes": True, "No": False}
    source = field["items"] if field.get("type") == "array" else field
    if labelled := source.get("oneOf") or source.get("anyOf"):
        return {str(option["title"]): option["const"] for option in labelled}
    values = source.get("enum") or []
    labels = source.get("enumNames") or []
    shown = labels if len(labels) == len(values) else values
    return dict(zip(map(str, shown), values, strict=True))
