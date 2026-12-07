"""The resolve route refuses an ``accept`` that leaves a question unanswered (W-205)."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from unittest.mock import MagicMock

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from omnigent.errors import OmnigentError
from omnigent.runtime import pending_elicitations
from omnigent.server import ask_user_question
from omnigent.server.routes.sessions import routes_elicitations
from omnigent.server.schemas import ElicitationRequestEvent, ElicitationRequestParams

_SESSION = "conv_question_resolve"
_ELICITATION = "elicit_question_resolve"
_QUESTIONS = {
    "questions": [
        {"question": "Which fix?", "options": [{"label": "A"}], "multiSelect": False},
        {"question": "Which files?", "options": [{"label": "x"}], "multiSelect": True},
    ]
}


@pytest.fixture
def resolved(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Record what reaches the shared resolver instead of resolving anything."""
    calls: list[dict[str, Any]] = []

    async def _resolve(_session: str, data: dict[str, Any], *_args: object) -> None:
        calls.append(data)

    async def _no_writes(*_args: object) -> None:
        return None

    monkeypatch.setattr(routes_elicitations, "_resolve_elicitation", _resolve)
    monkeypatch.setattr(routes_elicitations, "_apply_pending_policy_ask_writes", _no_writes)
    return calls


@pytest.fixture
def client(resolved: list[dict[str, Any]]) -> Iterator[TestClient]:
    router = APIRouter(prefix="/v1")
    store = MagicMock()
    routes_elicitations.register_elicitations_routes(
        router, conversation_store=store, agent_store=MagicMock()
    )
    app = FastAPI()
    app.include_router(router)

    @app.exception_handler(OmnigentError)
    async def _handler(_request: object, exc: OmnigentError) -> JSONResponse:
        return JSONResponse({"error": str(exc)}, status_code=400)

    pending_elicitations.record_publish(
        _SESSION,
        ElicitationRequestEvent(
            type="response.elicitation_request",
            elicitation_id=_ELICITATION,
            params=ElicitationRequestParams(
                mode="form",
                message="Claude wants to call **AskUserQuestion**",
                requestedSchema=None,
                url=None,
                phase="pre_tool_use",
                policy_name="claude_native_permission",
                ask_user_question=_QUESTIONS,
            ),
        ).model_dump(),
    )
    yield TestClient(app)
    pending_elicitations.resolve(_SESSION, _ELICITATION)


def _resolve(client: TestClient, body: dict[str, Any]) -> Any:
    return client.post(f"/v1/sessions/{_SESSION}/elicitations/{_ELICITATION}/resolve", json=body)


def test_accept_without_content_is_rejected_and_not_resolved(
    client: TestClient, resolved: list[dict[str, Any]]
) -> None:
    response = _resolve(client, {"action": "accept"})

    assert response.status_code == 400
    assert "Which fix?" in response.json()["error"]
    assert resolved == []


def test_accept_missing_one_answer_names_only_that_question(
    client: TestClient, resolved: list[dict[str, Any]]
) -> None:
    response = _resolve(client, {"action": "accept", "content": {"Which fix?": "A"}})

    assert response.status_code == 400
    assert "Which files?" in response.json()["error"]
    assert "Which fix?" not in response.json()["error"]
    assert resolved == []


def test_accept_with_every_answer_resolves(
    client: TestClient, resolved: list[dict[str, Any]]
) -> None:
    content = {"Which fix?": "A", "Which files?": ["x"]}

    response = _resolve(client, {"action": "accept", "content": content})

    assert response.status_code == 202
    assert resolved[0]["content"] == content


@pytest.mark.parametrize("action", ["decline", "cancel"])
def test_decline_and_cancel_need_no_answers(
    client: TestClient, resolved: list[dict[str, Any]], action: str
) -> None:
    assert _resolve(client, {"action": action}).status_code == 202
    assert resolved[0]["action"] == action


@pytest.mark.parametrize(
    ("answer", "multi", "expected"),
    [
        ("A", False, True),
        ("  ", False, False),
        (None, False, False),
        (["A"], False, False),
        (["A"], True, True),
        ([], True, False),
        ([1], True, False),
    ],
)
def test_unanswered_questions_answer_shapes(answer: object, multi: bool, expected: bool) -> None:
    params = {"ask_user_question": {"questions": [{"question": "Q?", "multiSelect": multi}]}}
    content = {} if answer is None else {"Q?": answer}

    missing = ask_user_question.unanswered_questions(params, "accept", content)

    assert (missing == []) is expected


def test_other_elicitations_are_not_checked() -> None:
    assert ask_user_question.unanswered_questions({"phase": "x"}, "accept", None) == []
    assert ask_user_question.unanswered_questions(None, "accept", None) == []
