"""Native Copilot's ``ask_user`` tool, answered on the web's question card.

A hook cannot fill in Copilot's own form, but the reason of its ``deny`` reaches the model as
the tool's result. So the answer goes back as that reason, and the terminal shows no form.
"""

from __future__ import annotations

import json
import secrets
import time
from pathlib import Path
from typing import Any, NamedTuple

ASK_USER_TOOL = "ask_user"
_CONNECT_TIMEOUT_S = 5.0
_ANSWERED = "The user answered this question in Omnigent. This is the answer, not a refusal: "
_GO_ON = (
    " Nothing was chosen or refused. Go on with a sensible default and say which one, or ask in "
    "your reply and end the turn."
)
_DISMISSED = "The user closed this question without an answer." + _GO_ON
_NOBODY = "Nobody answered this question." + _GO_ON
_NOT_SHOWN = "This question cannot be shown as a form. Ask it in your reply and end the turn."


class _Field(NamedTuple):
    name: str
    question: dict[str, Any]
    # What Copilot expects for each label on the card.
    values: dict[str, object]


def ask_person(bridge_dir: Path, arguments: object, started_at: float) -> dict[str, object]:
    """Show one ``ask_user`` call as a card and return the hook's answer for it.

    :param started_at: When the hook started; Copilot opens its own form once the hook's time
        is up, and a policy card may have used part of it.
    """
    from omnigent._fork.copilot_native_approvals import use_relay
    from omnigent.harnesses.copilot_native.bridge import APPROVAL_HOOK_TIMEOUT_S
    from omnigent.native.native_policy_hook import policy_hook_deadline, post_hook_elicitation

    try:
        fields = _fields(arguments)
    except (AttributeError, KeyError, TypeError, ValueError):
        return _tell(_NOT_SHOWN)
    server_url, session_id = use_relay(bridge_dir)
    deadline = policy_hook_deadline(APPROVAL_HOOK_TIMEOUT_S, started_at)
    result = post_hook_elicitation(
        {
            "elicitation_id": f"elicit_copilot_question_{secrets.token_hex(16)}",
            "agent": "Copilot",
            "operation_type": "question",
            "message": "Copilot is asking a question",
            "policy_name": "copilot_native_ask_question",
            "ask_user_question": {"questions": [field.question for field in fields]},
        },
        server_url=server_url,
        session_id=session_id,
        endpoint="native-permission-request",
        label="copilot",
        read_timeout_s=max(0.0, deadline - time.monotonic()),
        connect_timeout_s=_CONNECT_TIMEOUT_S,
    )
    if result is None:
        return _tell(_NOBODY)
    content = result.get("content")
    if result.get("action") != "accept" or not isinstance(content, dict):
        return _tell(_DISMISSED)
    answers = {}
    for name, question, values in fields:
        answer = content.get(question["question"])
        if isinstance(answer, list):
            answer = [values.get(label, label) for label in answer]
        elif isinstance(answer, str):
            answer = values.get(answer, answer)
        if answer not in (None, "", []):
            answers[name] = answer
    return _tell(_ANSWERED + json.dumps(answers, ensure_ascii=False) if answers else _DISMISSED)


def _tell(reason: str) -> dict[str, object]:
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
        question: dict[str, Any] = {
            "question": " - ".join(filter(None, (message, title, field.get("description")))),
            "options": [
                {"label": label, **({"description": "Default"} if value in defaults else {})}
                for label, value in values.items()
            ],
            "multiSelect": field.get("type") == "array",
        }
        if not values and (default is not None or name not in required):
            # Unlike the card's plain text row, this one may stay empty.
            question["textInput"] = {"default": "" if default is None else str(default)}
        fields.append(_Field(name, question, values))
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
