"""Codex SDK ``item/tool/requestUserInput`` bridge and unknown-request replies."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from omnigent.inner import codex_sdk_question as question
from omnigent.inner.codex_executor import CodexExecutor
from omnigent.inner.codex_sdk_policy_hook import _OWNER_ATTR
from omnigent.server.schemas import ElicitationResult

# Recorded app-server request frame.
REQUEST_FRAME: dict[str, Any] = {
    "id": 7,
    "method": "item/tool/requestUserInput",
    "params": {
        "threadId": "thr_1",
        "turnId": "turn_1",
        "itemId": "item_1",
        "questions": [
            {
                "id": "framework",
                "header": "Framework",
                "question": "Which framework?",
                "isOther": False,
                "isSecret": False,
                "options": [
                    {"label": "React", "description": "Component library"},
                    {"label": "Vue", "description": "Progressive framework"},
                ],
            }
        ],
    },
}


class _Owner:
    """An executor whose cards the person answers with *content*, or does not answer."""

    def __init__(
        self, content: dict[str, Any] | None = None, error: Exception | None = None
    ) -> None:
        self.result = ElicitationResult(action="accept" if content else "decline", content=content)
        self.error = error
        self.seen: list[list[dict[str, Any]]] = []

    async def _form_elicitation_handler(self, _card_id: str, params: Any) -> ElicitationResult:
        self.seen.append(params.ask_user_question["questions"])
        if self.error is not None:
            raise self.error
        return self.result


class _Session:
    elicitation_handler: object | None = None

    def __init__(self, owner: object | None) -> None:
        self.sent: list[dict[str, Any]] = []
        if owner is not None:
            setattr(self, _OWNER_ATTR, owner)

    async def _send_message(self, frame: dict[str, Any]) -> None:
        self.sent.append(frame)


@pytest.mark.asyncio
async def test_a_question_without_choices_is_shown_and_answered() -> None:
    owner = _Owner({"framework": "React", "Why?": "It is known here"})
    session = _Session(owner)
    [choices] = REQUEST_FRAME["params"]["questions"]
    questions = [choices, {"id": "why", "question": "Why?", "options": None}]

    await question.answer_user_input(session, {"id": 7, "params": {"questions": questions}})

    [shown] = owner.seen
    assert [(q["question"], [o["label"] for o in q["options"]]) for q in shown] == [
        ("Which framework?", ["React", "Vue"]),
        ("Why?", []),
    ]
    answers = {
        "framework": {"answers": ["React"]},
        "why": {"answers": ["It is known here"]},
    }
    assert session.sent == [{"id": 7, "result": {"answers": answers}}]


@pytest.mark.asyncio
@pytest.mark.parametrize("params", [None, {}, {"questions": ["junk", {"question": "No id"}]}])
async def test_a_request_without_a_usable_question_gets_an_empty_answer(params: object) -> None:
    owner = _Owner({"answer": "x"})
    session = _Session(owner)
    await question.answer_user_input(session, {"id": 7, "params": params})
    assert session.sent == [{"id": 7, "result": {"answers": {}}}]
    assert owner.seen == []


def test_the_adapter_gives_codex_its_form_bridge() -> None:
    executor = CodexExecutor(codex_path="/bin/echo")
    # The adapter fills this name in an executor that has it empty.
    assert executor._form_elicitation_handler is None


@pytest.mark.asyncio
async def test_decline_still_replies() -> None:
    session = _Session(_Owner())
    await question.answer_user_input(session, REQUEST_FRAME)
    assert session.sent == [{"id": 7, "result": {"answers": {}}}]


@pytest.mark.asyncio
async def test_handler_failure_still_replies() -> None:
    session = _Session(_Owner(error=RuntimeError("boom")))
    await question.answer_user_input(session, REQUEST_FRAME)
    assert session.sent == [{"id": 7, "result": {"answers": {}}}]


@pytest.mark.asyncio
async def test_no_handler_replies_empty() -> None:
    session = _Session(None)
    await question.answer_user_input(session, REQUEST_FRAME)
    assert session.sent == [{"id": 7, "result": {"answers": {}}}]


@pytest.mark.asyncio
async def test_unknown_request_gets_error_reply() -> None:
    session = _Session(None)
    frame = {"id": 9, "method": "item/somethingNew/request", "params": {}}
    question.dispatch_server_request(session, frame)
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert session.sent == [
        {
            "id": 9,
            "error": {"code": -32601, "message": "Unsupported request: item/somethingNew/request"},
        }
    ]


@pytest.mark.asyncio
async def test_dispatch_ignores_notifications_and_tool_calls() -> None:
    session = _Session(None)
    question.dispatch_server_request(session, {"method": "turn/started", "params": {}})
    question.dispatch_server_request(session, {"id": 3, "method": "item/tool/call", "params": {}})
    await asyncio.sleep(0)
    assert session.sent == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "replies"),
    [
        ("item/commandExecution/requestApproval", 0),
        ("item/tool/requestUserInput", 0),
        ("item/somethingNew/request", 1),
    ],
)
async def test_a_session_that_relays_approvals_answers_them_itself(
    method: str, replies: int
) -> None:
    """Upstream's Databricks Genie executor sets the handler; a second reply would refuse it."""
    session = _Session(_Owner({"framework": "React"}))
    frame = {**REQUEST_FRAME, "method": method}

    session.elicitation_handler = None
    question.dispatch_server_request(session, frame)
    session.elicitation_handler = object()
    question.dispatch_server_request(session, frame)
    for _ in range(3):
        await asyncio.sleep(0)

    assert len(session.sent) == 1 + replies


@pytest.mark.asyncio
async def test_wrapper_replies_through_reader_hook() -> None:
    seen: list[Any] = []
    wrapped = question.wrap_note_native_activity(lambda self, message: seen.append(message))
    session = _Session(_Owner({"Which framework?": "Vue"}))
    wrapped(session, REQUEST_FRAME)
    for _ in range(3):
        await asyncio.sleep(0)
    assert seen == [REQUEST_FRAME]
    assert session.sent[0]["result"] == {"answers": {"framework": {"answers": ["Vue"]}}}
