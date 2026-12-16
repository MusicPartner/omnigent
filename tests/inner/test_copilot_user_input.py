"""Copilot's ``ask_user`` question reaches the web question form (W-207)."""

from __future__ import annotations

import sys
import types
from typing import Any

import pytest

from omnigent.inner.copilot_executor import (
    CopilotExecutor,
    _accepts_ask_user_variant,
    _CopilotSessionState,
)

_INVOCATION = {"session_id": "s"}
_REQUEST = {"question": "Which fix?", "choices": ["A", "B"], "allowFreeform": True}


def _install_sdk(monkeypatch: pytest.MonkeyPatch, *, takes_variant: bool) -> list[dict[str, Any]]:
    """Install a fake ``copilot`` SDK; returns the options each session is created with.

    *takes_variant* selects the SDK surface: the current ``create_session`` declares
    ``ask_user_variant``, the lockfile's older one does not.
    """
    created: list[dict[str, Any]] = []

    class _Current:
        def __init__(self, **_: Any) -> None:
            pass

        async def start(self) -> None:
            pass

        async def stop(self) -> None:
            pass

        async def create_session(
            self,
            *,
            on_user_input_request: Any = None,
            ask_user_variant: str | None = None,
            **options: Any,
        ) -> object:
            created.append(
                {
                    **options,
                    "on_user_input_request": on_user_input_request,
                    "ask_user_variant": ask_user_variant,
                }
            )
            return object()

    class _Older(_Current):
        async def create_session(
            self, *, on_user_input_request: Any = None, **options: Any
        ) -> object:
            created.append({**options, "on_user_input_request": on_user_input_request})
            return object()

    module = types.ModuleType("copilot")
    module.CopilotClient = _Current if takes_variant else _Older  # type: ignore[attr-defined]
    # ``_make_tools`` imports ``Tool`` even when no tool is bridged.
    module.Tool = object  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "copilot", module)
    return created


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


async def test_session_pins_the_legacy_ask_user_shape_the_bridge_answers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created = _install_sdk(monkeypatch, takes_variant=True)
    executor, _ = _executor({"answers": {}})

    await executor._ensure_session(_CopilotSessionState(), None, [], "", None)

    # The SDK sends no client kind, so the CLI's own default could be the elicitation
    # form, which this executor cannot answer (it declines with no card shown).
    assert len(created) == 1
    assert created[0]["on_user_input_request"] == executor._on_user_input_request
    assert created[0]["ask_user_variant"] == "legacy"


async def test_session_without_a_bridge_keeps_the_sdk_default_shape(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created = _install_sdk(monkeypatch, takes_variant=True)
    executor, _ = _executor(None)

    await executor._ensure_session(_CopilotSessionState(), None, [], "", None)

    assert len(created) == 1
    assert created[0]["on_user_input_request"] is None
    assert created[0]["ask_user_variant"] is None


async def test_an_sdk_without_the_variant_keyword_is_started_without_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created = _install_sdk(monkeypatch, takes_variant=False)
    executor, _ = _executor({"answers": {}})

    await executor._ensure_session(_CopilotSessionState(), None, [], "", None)

    assert "ask_user_variant" not in created[0]
    assert created[0]["on_user_input_request"] == executor._on_user_input_request


def test_the_variant_keyword_is_detected_from_the_sdk_signature() -> None:
    class _Declares:
        async def create_session(self, *, ask_user_variant: str | None = None) -> None:
            return None

    class _Lacks:
        async def create_session(self, *, model: str | None = None) -> None:
            return None

    assert _accepts_ask_user_variant(_Declares()) is True
    assert _accepts_ask_user_variant(_Lacks()) is False
    assert _accepts_ask_user_variant(object()) is False
