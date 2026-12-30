"""The context ring of a Copilot session shows the window that Copilot itself reports.

The model catalog holds the public size of a model, which is not what Copilot's offer of it
takes. The terminal posts Copilot's size itself; the SDK and ACP forms put it in the usage of
the turn, where the server takes it in place of the catalog's.
"""

from __future__ import annotations

import functools
from collections.abc import AsyncIterator, Callable
from typing import Any

from omnigent._fork.patches import Patch, register


def _with_the_reported_window(original: Callable[..., Any], module: Any) -> Any:
    @functools.wraps(original)
    def context_labels(resp_usage: dict[str, Any]) -> dict[str, str]:
        labels = original(resp_usage)
        window = resp_usage.get("context_window")
        if labels and isinstance(window, int) and window > 0:
            labels[module._LAST_CONTEXT_WINDOW_LABEL_KEY] = str(window)
        return labels

    return context_labels


def _keep_the_sdks_window(original: Callable[..., Any], _module: Any) -> Callable[..., Any]:
    """Move the window of the SDK's usage report into the usage of the turn."""

    @functools.wraps(original)
    async def run_turn(self: Any, *args: Any, **kwargs: Any) -> AsyncIterator[Any]:
        from omnigent._fork.copilot_session_report import SessionReport
        from omnigent.inner.executor import TurnComplete

        window = None
        async for event in original(self, *args, **kwargs):
            if isinstance(event, SessionReport) and event.context_window:
                window = event.context_window
                continue
            if isinstance(event, TurnComplete) and event.usage and window:
                event.usage["context_window"] = window
            yield event

    return run_turn


register(
    Patch(
        "omnigent.server.routes._sessions.orchestration",
        "_context_labels_from_turn_usage",
        _with_the_reported_window,
        "fbddf2e666ffae34",
        "keep the context window that a harness reports, over the catalog's",
    )
)
register(
    Patch(
        "omnigent.inner.copilot_executor",
        "CopilotExecutor.run_turn",
        _keep_the_sdks_window,
        "dcf8d7982b6fb7b3",
        "put the window that the Copilot SDK reports in the usage of the turn",
        layer=1,
    )
)
