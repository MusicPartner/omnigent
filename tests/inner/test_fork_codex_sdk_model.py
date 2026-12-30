"""Codex without a terminal runs the chosen model on a subscription, and names the one that ran."""

from __future__ import annotations

from typing import Any
from unittest.mock import Mock

import pytest

from omnigent.inner.codex_executor import CodexExecutor, _CodexAppServerSession
from omnigent.inner.codex_sdk_async_question import record_usage
from omnigent.inner.executor import ExecutorConfig, TurnComplete
from tests.inner.test_codex_executor import _FakeAppSession


async def _models_sent(provider: str, default: str | None, *chosen: str | None) -> list[Any]:
    """The model that Codex gets in one turn for each of *chosen*."""
    sessions: list[_FakeAppSession] = []

    def factory(**_kwargs: object) -> _FakeAppSession:
        sessions.append(_FakeAppSession([[TurnComplete(response="done")] for _ in chosen]))
        return sessions[-1]

    executor = CodexExecutor(
        codex_path="/bin/echo",
        model=default,
        model_provider_override=provider,
        app_session_factory=Mock(side_effect=factory),
    )
    sent = []
    for model in chosen:
        message = {"role": "user", "content": "hi", "session_id": "s1"}
        async for _ in executor.run_turn([message], [], "", ExecutorConfig(model=model)):
            pass
        sent.append(sessions[-1].calls[-1]["model"])
    await executor.close_session("s1")
    return sent


@pytest.mark.parametrize(
    ("provider", "default", "chosen", "sent"),
    [
        ("openai", None, "gpt-chosen", "gpt-chosen"),
        ("openai", "gpt-agent", None, "gpt-agent"),
        ("openai", None, None, None),
        # The subscription does not serve these.
        ("openai", None, "databricks-gpt-5-4", None),
        # Upstream's rule for a provider of the person's own configuration.
        ("Company", None, "gpt-chosen", None),
    ],
)
async def test_the_chosen_model_reaches_codex_on_a_subscription(
    provider: str, default: str | None, chosen: str | None, sent: str | None
) -> None:
    assert await _models_sent(provider, default, chosen) == [sent]


async def test_each_turn_decides_anew() -> None:
    models = ("gpt-chosen", None, "databricks-gpt-5-4", "gpt-other")
    assert await _models_sent("openai", None, *models) == ["gpt-chosen", None, None, "gpt-other"]


@pytest.mark.parametrize(
    ("asked", "booked"), [(None, "gpt-of-the-thread"), ("gpt-chosen", "gpt-chosen")]
)
def test_usage_names_the_model_that_ran(asked: str | None, booked: str) -> None:
    session = _CodexAppServerSession(codex_path="codex", cwd=".", env={}, tool_executor=None)
    session._thread_model = "gpt-of-the-thread"
    counts = {"inputTokens": 5, "cachedInputTokens": 0, "outputTokens": 2, "totalTokens": 7}

    record_usage(session, {"tokenUsage": {"total": counts, "last": counts}}, asked)

    assert session._last_turn_usage is not None
    assert session._last_turn_usage["model"] == booked
