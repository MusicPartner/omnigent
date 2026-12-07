"""Codex SDK ``item/tool/requestUserInput`` bridge and unknown-request replies."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from omnigent.inner import codex_sdk_question as question
from omnigent.inner.codex_sdk_policy_hook import _OWNER_ATTR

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
    def __init__(self, outcome: Any = None, error: Exception | None = None) -> None:
        self.outcome = outcome
        self.error = error
        self.seen: list[dict[str, Any]] = []

    async def _ask_question_handler(self, tool_input: dict[str, Any]) -> Any:
        self.seen.append(tool_input)
        if self.error is not None:
            raise self.error
        return self.outcome


class _Session:
    def __init__(self, owner: object | None) -> None:
        self.sent: list[dict[str, Any]] = []
        if owner is not None:
            setattr(self, _OWNER_ATTR, owner)

    async def _send_message(self, frame: dict[str, Any]) -> None:
        self.sent.append(frame)


def test_build_question_input_keeps_only_questions_with_options() -> None:
    params = {
        "questions": [
            {"id": "a", "question": "Pick?", "options": [{"label": "X"}, {"label": ""}]},
            {"id": "b", "question": "Free text?", "options": []},
            {"question": "No id", "options": [{"label": "X"}]},
            "junk",
        ]
    }
    assert question.build_question_input(params) == {
        "questions": [
            {"question": "Pick?", "options": [{"label": "X"}], "multiSelect": False},
        ]
    }


def test_build_user_input_result_maps_text_to_question_id() -> None:
    params = REQUEST_FRAME["params"]
    outcome = {"questions": [], "answers": {"Which framework?": "Vue"}}
    assert question.build_user_input_result(params, outcome) == {
        "answers": {"framework": {"answers": ["Vue"]}}
    }


@pytest.mark.parametrize(
    "outcome",
    ["The user dismissed the question without answering.", {"answers": {}}, None],
)
def test_build_user_input_result_empty_for_decline(outcome: object) -> None:
    assert question.build_user_input_result(REQUEST_FRAME["params"], outcome) == {"answers": {}}


@pytest.mark.asyncio
async def test_accept_replies_with_selected_answer() -> None:
    owner = _Owner({"answers": {"Which framework?": "React"}})
    session = _Session(owner)
    await question.answer_user_input(session, REQUEST_FRAME)
    assert session.sent == [
        {"id": 7, "result": {"answers": {"framework": {"answers": ["React"]}}}}
    ]
    assert owner.seen[0]["questions"][0]["question"] == "Which framework?"


@pytest.mark.asyncio
async def test_decline_still_replies() -> None:
    session = _Session(_Owner("The user dismissed the question without answering."))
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
async def test_wrapper_replies_through_reader_hook() -> None:
    seen: list[Any] = []
    wrapped = question.wrap_note_native_activity(lambda self, message: seen.append(message))
    session = _Session(_Owner({"answers": {"Which framework?": "Vue"}}))
    wrapped(session, REQUEST_FRAME)
    for _ in range(3):
        await asyncio.sleep(0)
    assert seen == [REQUEST_FRAME]
    assert session.sent[0]["result"] == {"answers": {"framework": {"answers": ["Vue"]}}}
