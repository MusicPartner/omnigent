"""The window that Copilot reports is what the context ring of the SDK and ACP forms shows."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from omnigent._fork import copilot_context_window, patches
from omnigent._fork.copilot_session_report import SessionReport, sdk_report
from omnigent.inner.executor import TextChunk, TurnComplete
from omnigent.llms import context_window
from omnigent.runtime.harnesses._scaffold import HarnessApp
from omnigent.server.schemas import Usage


@pytest.mark.parametrize(
    ("reported", "window"),
    [(272_000, "272000"), (None, "922000"), (0, "922000")],
)
def test_the_reported_window_wins_over_the_catalogs(
    reported: int | None, window: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    patches.install()
    from omnigent.server.routes._sessions import orchestration

    monkeypatch.setattr(context_window, "get_model_context_window", lambda _model: 922_000)
    usage = {"context_tokens": 5, "model": "some-model", "context_window": reported}
    labels = orchestration._context_labels_from_turn_usage(usage)
    assert labels["omnigent.last_context_window"] == window


def test_the_window_stays_out_of_the_published_schema() -> None:
    assert Usage(context_window=5).model_dump()["context_window"] == 5
    assert "context_window" not in Usage.model_json_schema()["properties"]


async def test_the_turns_terminal_event_carries_the_window() -> None:
    context = SimpleNamespace(
        response_id="resp_1",
        cancelled=asyncio.Event(),
        provider_usage={"context_tokens": 5, "context_window": 272_000},
        runtime_connection=None,
        native_acceptance=None,
    )
    done = asyncio.create_task(asyncio.sleep(0))
    await done
    event = await HarnessApp._build_terminal_event(Mock(), context, "agent", done, 1)
    assert event.response.usage is not None
    assert event.response.usage.context_window == 272_000


@pytest.mark.parametrize(
    ("data", "report"),
    [
        ({"tokenLimit": 272_000, "currentTokens": 5}, SessionReport(context_window=272_000)),
        ({"tokenLimit": 0}, None),
        ({}, None),
    ],
)
async def test_the_sdks_usage_report_names_the_window(
    data: dict[str, Any], report: SessionReport | None
) -> None:
    assert await sdk_report(None, "SessionEventType.SESSION_USAGE_INFO", data) == report


async def test_the_sdk_turn_ends_with_the_window_it_saw() -> None:
    async def original(_self: Any, *_args: Any) -> Any:
        yield SessionReport(context_window=272_000)
        yield TextChunk(text="hi")
        yield TurnComplete(response="hi", usage={"context_tokens": 5})

    run_turn = copilot_context_window._keep_the_sdks_window(original, None)
    text, end = [event async for event in run_turn(None, [])]
    assert text == TextChunk(text="hi")
    assert end.usage == {"context_tokens": 5, "context_window": 272_000}
